import asyncio

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from hashlib import sha256
from itertools import batched
from typing import Any

import httpx

from fastapi import UploadFile
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import BinaryContent
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.common.log import log
from backend.common.pagination import paging_data
from backend.core.conf import settings
from backend.plugin.ai_buddy.agent.capabilities.single_turn import assemble_single_turn_capabilities
from backend.plugin.ai_buddy.crud.crud_knowledge import (
    ai_buddy_knowledge_dao,
    knowledge_visibility_context,
)
from backend.plugin.ai_buddy.crud.crud_knowledge_base import ai_buddy_knowledge_base_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_index import ai_buddy_knowledge_index_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_page import ai_buddy_knowledge_page_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_publication import ai_buddy_publication_dao
from backend.plugin.ai_buddy.crud.crud_model import ai_buddy_model_dao
from backend.plugin.ai_buddy.crud.crud_provider import ai_buddy_provider_dao
from backend.plugin.ai_buddy.dataclasses import AIBuddyInvocationContext, ChatAgentDeps, KnowledgeHit, KnowledgeSegment
from backend.plugin.ai_buddy.enums import (
    AIBuddyChatGenerationType,
    AIBuddyModelKind,
    AIBuddyModelModality,
    AIBuddyOcrBackend,
    AIBuddyProviderType,
    AIBuddyUsageSource,
)
from backend.plugin.ai_buddy.model import (
    AIBuddyKnowledge,
    AIBuddyKnowledgeBase,
    AIBuddyKnowledgeIndex,
    AIBuddyKnowledgePublication,
    AIBuddyModel,
    AIBuddyProvider,
)
from backend.plugin.ai_buddy.provider.base import normalize_provider_api_host
from backend.plugin.ai_buddy.provider.openai import embed_openai_documents
from backend.plugin.ai_buddy.provider.registry import get_provider_adapter
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam
from backend.plugin.ai_buddy.schema.knowledge import (
    AIBuddyKnowledgePublicationParam,
    AIBuddyKnowledgeScope,
    CreateAIBuddyKnowledgeParam,
    GetAIBuddyKnowledgePublicationDetail,
)
from backend.plugin.ai_buddy.schema.knowledge_strategy import GetAIBuddyKnowledgeWikiPageDetail
from backend.plugin.ai_buddy.service.default_model_service import ai_buddy_default_model_service
from backend.plugin.ai_buddy.service.object_service import ai_buddy_object_service
from backend.plugin.ai_buddy.utils.blocking_io import run_blocking_compute, run_blocking_io
from backend.plugin.ai_buddy.utils.dynamic_config import load_ai_buddy_config
from backend.plugin.ai_buddy.utils.http_client import build_retry_http_client
from backend.plugin.ai_buddy.utils.knowledge_ocr import (
    join_ocr_segments,
    ocr_images_with_mistral,
    ocr_images_with_onnx,
    ocr_images_with_paddleocr,
    resolve_ocr_backend,
)
from backend.plugin.ai_buddy.utils.knowledge_parser import parse_knowledge_uploads
from backend.plugin.ai_buddy.utils.knowledge_rerank import rerank_scores
from backend.plugin.ai_buddy.utils.knowledge_retrieval import (
    query_variants,
    refers_to_department,
    rerank_query,
)
from backend.plugin.ai_buddy.utils.model_catalog import require_model_kind
from backend.plugin.ai_buddy.utils.object_key import build_knowledge_key, build_knowledge_source_key
from backend.plugin.ai_buddy.utils.onnx_embed import (
    embed_onnx_texts,
    onnx_embedding_revision,
    require_onnx_model_downloaded,
)
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID, is_visible_owner
from backend.plugin.ai_buddy.utils.qdrant_store import (
    KEYWORD_MODEL_ID,
    adjacent_passages,
    delete_knowledge_points,
    get_chunk_vectors,
    knowledge_collection_name,
    search_knowledge_points,
    upsert_knowledge_chunks,
)
from backend.plugin.ai_buddy.utils.text_vector import input_units, knowledge_outline, structured_chunks
from backend.plugin.s3.service.file_service import s3_file_service
from backend.plugin.s3.utils.file_ops import put_bytes
from backend.plugin.s3.utils.text_store import read_text, require_storage
from backend.utils.timezone import timezone

_INDEX_BATCH_SIZE = 32
type SearchGroups = dict[tuple[str, int | None, str | None, str | None, str, str], list[int]]


class EmbeddingUnavailable(errors.RequestError):
    """仅标识生成向量阶段的模型故障"""


async def _require_knowledge_base(
    *, db: AsyncSession, knowledge_base_id: int, user_id: int, is_superuser: bool
) -> None:
    """
    校验知识库存在且对当前用户可见

    :param db: 数据库会话
    :param knowledge_base_id: 知识库 ID
    :param user_id: 当前用户 ID
    :param is_superuser: 是否为后台超级管理员
    :return:
    """
    knowledge_base = await ai_buddy_knowledge_base_dao.get_visible(
        db, knowledge_base_id, user_id=user_id, is_superuser=is_superuser
    )
    if knowledge_base is None:
        raise errors.NotFoundError(msg='知识库不存在')


async def _run_ocr_in_thread(
    func: Callable[[Sequence[KnowledgeSegment]], list[str]],
    images: Sequence[KnowledgeSegment],
    *,
    timeout: float,
) -> list[str]:
    """
    在请求级总时限内运行同步 OCR 后端

    :param func: OCR 函数
    :param images: 待识别图片
    :param timeout: 剩余秒数
    :return:
    """
    if timeout <= 0:
        raise errors.RequestError(msg='OCR 处理超时')
    try:
        return await asyncio.wait_for(run_blocking_io(func, images), timeout=timeout)
    except TimeoutError as exc:
        raise errors.RequestError(msg='OCR 处理超时') from exc


class AIBuddyKnowledgeService:
    """AI 知识服务类"""

    @staticmethod
    async def get_managed_base(
        *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool, lock: bool = False
    ) -> AIBuddyKnowledgeBase:
        base = await ai_buddy_knowledge_base_dao.lock(db, pk) if lock else await ai_buddy_knowledge_base_dao.get(db, pk)
        if not base or (not is_superuser and (base.user_id != user_id or base.user_id == SYSTEM_OWNER_USER_ID)):
            raise errors.NotFoundError(msg='知识库不存在或不可管理')
        return base

    async def resolve_embed_binding(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        provider_id: int | None,
        model_id: str | None,
    ) -> tuple[int | None, str | None]:
        """
        解析向量模型，知识库未指定时使用 RAG 配置的本地模型或默认远程模型

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param provider_id: 供应商 ID
        :param model_id: 模型 ID
        :return:
        """
        selected_model = (model_id or '').strip() or None
        if provider_id is None and selected_model == KEYWORD_MODEL_ID:
            return None, KEYWORD_MODEL_ID
        if provider_id is None and selected_model:
            return None, await run_blocking_io(require_onnx_model_downloaded, selected_model)
        if provider_id is None:
            if settings.AI_BUDDY_EMBEDDING_BACKEND == 'onnx':
                try:
                    return None, await run_blocking_io(
                        require_onnx_model_downloaded, settings.AI_BUDDY_ONNX_EMBEDDING_MODEL
                    )
                except errors.RequestError:
                    return None, KEYWORD_MODEL_ID
            default = await ai_buddy_default_model_service.get_enabled_or_none(
                db=db,
                kind=AIBuddyModelKind.embedding,
            )
            if default is None:
                return None, KEYWORD_MODEL_ID
            return default.provider_id, default.model_id
        if selected_model is None:
            raise errors.RequestError(msg='向量化供应商和模型需要同时指定')
        provider = await ai_buddy_provider_dao.get(db, provider_id)
        model = await ai_buddy_model_dao.get_by_model_and_provider(db, selected_model, provider_id)
        self._validate_embedding_model(user_id=user_id, provider=provider, model=model)
        return provider_id, selected_model

    @staticmethod
    def _validate_embedding_model(
        *, user_id: int, provider: AIBuddyProvider | None, model: AIBuddyModel | None
    ) -> None:
        """
        校验知识库所属用户对向量模型的访问权限和模型可用性

        :param user_id: 知识库所属用户 ID
        :param provider: 供应商
        :param model: 向量模型
        :return:
        """
        if provider is None or not is_visible_owner(owner_id=provider.user_id, user_id=user_id):
            raise errors.NotFoundError(msg='向量化供应商不存在')
        if not provider.status:
            raise errors.RequestError(msg='向量化供应商已停用')
        if model is None:
            raise errors.NotFoundError(msg='向量化模型不存在')
        if not model.status:
            raise errors.RequestError(msg='向量化模型已停用')
        require_model_kind(model, AIBuddyModelKind.embedding, msg='向量化请选择向量模型')

    @staticmethod
    async def encoder_digest(*, provider: AIBuddyProvider | None, model_id: str, revision: str) -> str:
        """固定实际部署与编码方式，密钥轮换不改变向量空间"""
        if provider is None and model_id == KEYWORD_MODEL_ID:
            return 'keywords-v1'
        if provider is None:
            deployment = ('onnx', await run_blocking_io(onnx_embedding_revision, model_id))
        else:
            deployment = (provider.id, provider.type, provider.api_host.strip().rstrip('/'))
        return sha256(repr(('document-v1', deployment, model_id, revision)).encode()).hexdigest()

    @staticmethod
    def document_stamp(*, knowledge: AIBuddyKnowledge) -> str:
        """正文键按文档唯一，资料修订及标题变化都使原切片失效"""
        updated = knowledge.updated_time or knowledge.created_time
        return sha256(
            repr((
                knowledge.id,
                knowledge.title,
                knowledge.source,
                knowledge.storage_id,
                knowledge.object_key,
                updated.timestamp(),
            )).encode()
        ).hexdigest()

    @staticmethod
    async def _embed_texts(  # ruff: ignore[complex-structure]
        *,
        db: AsyncSession | None,
        texts: Sequence[str],
        provider_id: int | None,
        model_id: str | None,
        provider: AIBuddyProvider | None = None,
    ) -> list[list[float]]:
        """
        用指定供应商模型生成文本向量

        :param db: 数据库会话
        :param texts: 文本列表
        :param provider_id: 供应商 ID
        :param model_id: 模型 ID
        :param provider: 批量重建时预先加载的供应商
        :return:
        """
        if not texts:
            return []
        if provider_id is None:
            try:
                return await run_blocking_compute(embed_onnx_texts, model_id or '', texts)
            except Exception as exc:
                raise EmbeddingUnavailable(msg='本地向量模型调用失败') from exc
        if not model_id:
            raise EmbeddingUnavailable(msg='请先配置默认向量模型')
        if provider is None and db is not None:
            provider = await ai_buddy_provider_dao.get(db, provider_id)
        if not provider or not provider.status:
            raise EmbeddingUnavailable(msg='向量化供应商不可用')
        if not provider.api_key.strip() or not provider.api_host.strip():
            raise EmbeddingUnavailable(msg='向量化供应商缺少接口地址或密钥')

        try:
            host = normalize_provider_api_host(AIBuddyProviderType(provider.type), provider.api_host)
            multimodal = host.endswith('/embeddings/multimodal') or model_id.lower().startswith(
                'doubao-embedding-vision'
            )
            base_url = host.removesuffix('/embeddings/multimodal').removesuffix('/embeddings')
            api_key = provider.api_key.strip()
            embeddings: list[list[float]] = []
            if not multimodal:
                try:
                    embeddings = await embed_openai_documents(
                        model_name=model_id, base_url=base_url, api_key=api_key, texts=texts
                    )
                except ModelHTTPError as exc:
                    error_text = str(exc.body).lower()
                    if exc.status_code != 400 or not (
                        '/embeddings/multimodal' in error_text
                        or ('doubao-embedding-vision' in error_text and 'does not support this api' in error_text)
                    ):
                        raise
                    multimodal = True
            if multimodal:
                async with httpx.AsyncClient(timeout=30) as client:
                    headers = {'Authorization': f'Bearer {api_key}'}
                    # 多模态接口会融合一次输入为一个向量，切片需要独立请求
                    for text in texts:
                        response = await client.post(
                            f'{base_url}/embeddings/multimodal',
                            headers=headers,
                            json={
                                'model': model_id,
                                'input': [{'type': 'text', 'text': text}],
                                'encoding_format': 'float',
                            },
                        )
                        response.raise_for_status()
                        item = response.json().get('data')
                        if not isinstance(item, dict):
                            raise TypeError('多模态嵌入接口返回向量无效')
                        vector = item.get('embedding')
                        if not isinstance(vector, list):
                            raise TypeError('多模态嵌入接口返回向量无效')
                        embeddings.append([float(value) for value in vector])
            if len(embeddings) != len(texts) or any(not vector for vector in embeddings):
                raise ValueError('嵌入接口返回向量无效或数量不匹配')
        except Exception as exc:
            log.warning(f'嵌入模型调用失败: {type(exc).__name__}')
            raise EmbeddingUnavailable(msg='向量化失败，请检查供应商和模型') from exc
        return embeddings

    def page_data(
        self, *, knowledge: AIBuddyKnowledge, recipe: str, object_key: str | None = None, storage_id: int | None = None
    ) -> dict[str, Any]:
        """自动生成有来源的文档导航信息，原文按版本单独定位"""
        outline = knowledge_outline(knowledge.title, knowledge.content)
        outline['bytes'] = len(knowledge.content.encode())
        return {
            'knowledge_id': knowledge.id,
            'knowledge_base_id': knowledge.knowledge_base_id,
            'stamp': self.document_stamp(knowledge=knowledge),
            'recipe': recipe,
            'outline': outline,
            'object_key': object_key,
            'storage_id': storage_id,
        }

    async def wiki(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        topic: str,
        base_id: int | None = None,
        before_id: int | None = None,
        is_superuser: bool = False,
        effective_on: date | None = None,
        conditions: dict[str, str] | None = None,
    ) -> list[GetAIBuddyKnowledgeWikiPageDetail]:
        """按相同的当前权限、日期和业务条件组装可追溯的跨文档目录"""
        scope = AIBuddyKnowledgeScope(on=effective_on or timezone.now().date(), conditions=conditions or {})
        with knowledge_visibility_context(user_id=user_id, is_superuser=is_superuser and base_id is not None):
            rows = await ai_buddy_knowledge_dao.get_wiki(
                db, user_id=user_id, base_id=base_id, topic=topic.strip(), before_id=before_id, scope=scope
            )
        pages = {}
        for doc, page, _ in rows:
            if page and page.stamp == self.document_stamp(knowledge=doc):
                pages[doc.id] = page.outline
        missing = [doc for doc, _, _ in rows if doc.id not in pages and doc.object_key]
        if missing:
            contents = await ai_buddy_object_service.read_texts(
                db=db, targets=[(row.storage_id, row.object_key) for row in missing]
            )
            for doc, text in zip(missing, contents, strict=True):
                pages[doc.id] = knowledge_outline(doc.title, text)
        result = []
        for doc, _, pub in rows:
            outline = pages.get(doc.id)
            if not outline:
                continue
            topics = set(outline['topics'])
            linked = [pk for pk, item in pages.items() if pk != doc.id and topics.intersection(item['topics'])]
            result.append(
                GetAIBuddyKnowledgeWikiPageDetail(
                    knowledge_id=doc.id,
                    title=doc.title,
                    topic=outline['topic'],
                    summary=outline['summary'],
                    headings=outline['headings'],
                    related=linked[:5],
                    status=pub.status if pub else 'reference',
                    scope=pub.scope if pub else None,
                )
            )
        return result

    async def index_document(
        self,
        *,
        knowledge: AIBuddyKnowledge,
        provider: AIBuddyProvider | None,
        version: AIBuddyKnowledgeIndex | None,
        reuse: str | None = None,
        estimate: bool = False,
        unit: str = 'characters',
    ) -> tuple[int, int, int]:
        """估算和实际编码共用分段及缓存判定，返回总片数、缺失输入数和计价单位数"""
        chunks = await run_blocking_compute(
            structured_chunks,
            knowledge.title,
            knowledge.content,
            scenario=version.details.get('scenario', 'general') if version else 'general',
            chunk_chars=version.chunk_chars if version else settings.AI_BUDDY_RAG_CHUNK_CHARS,
            overlap=version.overlap if version else settings.AI_BUDDY_RAG_CHUNK_OVERLAP,
        )
        provider_id = version.provider_id if version else knowledge.provider_id
        model_id = version.model_id if version else knowledge.model_id
        collection = (
            version.collection if version else knowledge_collection_name(provider_id=provider_id, model_id=model_id)
        )
        if version and provider_id is None and model_id == KEYWORD_MODEL_ID:
            if not estimate:
                await upsert_knowledge_chunks(
                    knowledge_id=knowledge.id,
                    base_id=knowledge.knowledge_base_id,
                    title=knowledge.title,
                    source=knowledge.source,
                    chunks=chunks,
                    embeddings=None,
                    collection_name=collection,
                    stamp=self.document_stamp(knowledge=knowledge),
                )
            return len(chunks), 0, 0
        if provider_id is not None and (provider is None or provider.id != provider_id):
            raise errors.RequestError(msg='向量化供应商不可用')
        vectors = {}
        if version:
            for name in dict.fromkeys((collection, reuse)):
                if name:
                    missing = [text for text in chunks if text not in vectors]
                    if not missing:
                        break
                    vectors.update(
                        await get_chunk_vectors(collection_name=name, knowledge_id=knowledge.id, chunks=missing)
                    )
        pending = list(dict.fromkeys(text for text in chunks if text not in vectors))
        units = await run_blocking_compute(input_units, pending, unit) if pending else 0
        if estimate:
            return len(chunks), len(pending), units
        for batch in batched(pending, _INDEX_BATCH_SIZE):
            fresh = await self._embed_texts(
                db=None, texts=batch, provider=provider, provider_id=provider_id, model_id=model_id
            )
            vectors.update(zip(batch, fresh, strict=True))
        await upsert_knowledge_chunks(
            knowledge_id=knowledge.id,
            base_id=knowledge.knowledge_base_id,
            title=knowledge.title,
            source=knowledge.source,
            chunks=chunks,
            embeddings=[vectors[text] for text in chunks],
            collection_name=collection,
            stamp=self.document_stamp(knowledge=knowledge) if version else None,
        )
        return len(chunks), len(pending), units

    @staticmethod
    async def get_all(
        *,
        db: AsyncSession,
        user_id: int,
        knowledge_base_id: int | None = None,
        include_content: bool = True,
        is_superuser: bool = False,
    ) -> Sequence[AIBuddyKnowledge]:
        """
        获取知识文档

        :param db: 数据库会话
        :param user_id: 当前用户 ID
        :param knowledge_base_id: 知识库 ID
        :param include_content: 是否从对象存储读取正文
        :param is_superuser: 是否为后台超级管理员
        :return:
        """
        if knowledge_base_id is not None:
            await _require_knowledge_base(
                db=db, knowledge_base_id=knowledge_base_id, user_id=user_id, is_superuser=is_superuser
            )
        knowledge_rows = await ai_buddy_knowledge_dao.get_all_visible(
            db, knowledge_base_id, user_id=user_id, is_superuser=is_superuser
        )
        contents = (
            await ai_buddy_object_service.read_texts(
                db=db, targets=[(row.storage_id, row.object_key) for row in knowledge_rows]
            )
            if include_content
            else [''] * len(knowledge_rows)
        )
        for knowledge, content in zip(knowledge_rows, contents, strict=True):
            knowledge.content = content
        return knowledge_rows

    @staticmethod
    def parse_conditions(*, scope: str | None) -> dict[str, str]:
        """解析管理员录入的适用范围，纯文本范围只随证据展示"""
        conditions = {}
        if scope and '=' in scope:
            for expression in scope.replace('；', ';').split(';'):
                key, _, value = expression.partition('=')
                key, value = key.strip(), value.strip()
                if not key or not value or key in conditions or len(conditions) >= 8:
                    raise errors.RequestError(msg='请使用“条件=值”格式，用分号分隔最多 8 个不重复条件')
                conditions[key] = value
        return conditions

    async def publication(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        is_superuser: bool,
        base_id: int,
        doc_id: int,
        obj: AIBuddyKnowledgePublicationParam | None = None,
    ) -> GetAIBuddyKnowledgePublicationDetail:
        """管理文件在问答中的适用条件，无需变更正文或文档向量"""
        base = await self.get_managed_base(
            db=db, pk=base_id, user_id=user_id, is_superuser=is_superuser, lock=obj is not None
        )
        doc = await ai_buddy_knowledge_dao.select_model_by_column(db, id=doc_id, knowledge_base_id=base_id, deleted=0)
        if not doc:
            raise errors.NotFoundError(msg='文档不存在')
        existing = await ai_buddy_publication_dao.select_model_by_column(db, knowledge_id=doc_id, deleted=0)
        if not obj:
            return (
                GetAIBuddyKnowledgePublicationDetail.model_validate(existing)
                if existing
                else GetAIBuddyKnowledgePublicationDetail()
            )
        if obj.status == 'published' and base.user_id != SYSTEM_OWNER_USER_ID:
            raise errors.RequestError(msg='仅系统知识库可标注正式文件')
        conditions = self.parse_conditions(scope=obj.scope)
        if existing:
            await ai_buddy_publication_dao.update_model_by_column(
                db, {**obj.model_dump(), 'conditions': conditions}, id=existing.id, deleted=0
            )
        else:
            await ai_buddy_publication_dao.create_model(
                db, obj, knowledge_id=doc_id, knowledge_base_id=base_id, conditions=conditions
            )
        return GetAIBuddyKnowledgePublicationDetail.model_validate(obj)

    @staticmethod
    def _evidence(*, knowledge: AIBuddyKnowledge, publication: AIBuddyKnowledgePublication | None, content: str) -> str:
        """为问答片段附上数据库中的文件状态与适用范围"""
        if not publication:
            return content
        status = (
            '正式文件'
            if publication.status == 'published' and knowledge.user_id == SYSTEM_OWNER_USER_ID
            else '参考资料'
        )
        period = f'{publication.effective_from or "未注明"} 至 {publication.effective_until or "未注明"}'
        return f'【{status} · {publication.scope or "适用范围未注明"} · {period}】\n{content}'

    async def get_evidence(
        self,
        *,
        db: AsyncSession,
        pk: int,
        user_id: int,
        conditions: dict[str, str] | None = None,
        effective_on: date | None = None,
    ) -> AIBuddyKnowledge:
        """按当前权限和业务日期读取可用于回答的资料"""
        with knowledge_visibility_context(user_id=user_id):
            rows = await ai_buddy_knowledge_dao.get_search_documents(
                db,
                user_id=user_id,
                ids=[pk],
                scope=AIBuddyKnowledgeScope(on=effective_on or timezone.now().date(), conditions=conditions or {}),
            )
        if not rows:
            raise errors.NotFoundError(msg='知识不存在或在所选日期不适用')
        knowledge, _, pub = rows[0]
        if not knowledge.object_key:
            raise errors.NotFoundError(msg='知识正文不存在')
        active = await ai_buddy_knowledge_index_dao.get_active(db, knowledge.knowledge_base_id)
        recipe = active.details.get('recipe', 'source') if active else 'source'
        page = (await ai_buddy_knowledge_page_dao.lookup(db, [pk], recipe)).get(pk) if recipe != 'source' else None
        if recipe != 'source' and (not page or page.stamp != self.document_stamp(knowledge=knowledge)):
            raise errors.NotFoundError(msg='当前版本的正文不可用，请联系管理员核验')
        if page and page.object_key:
            content = await read_text(db=db, key=page.object_key, storage_id=page.storage_id)
        else:
            content = await read_text(db=db, key=knowledge.object_key, storage_id=knowledge.storage_id)
        knowledge.content = self._evidence(knowledge=knowledge, publication=pub, content=content)
        return knowledge

    @staticmethod
    async def get(
        *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool = False, knowledge_base_id: int | None = None
    ) -> AIBuddyKnowledge:
        """
        获取知识详情

        :param db: 数据库会话
        :param pk: 知识 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为后台超级管理员
        :param knowledge_base_id: 限定所属知识库 ID
        :return:
        """
        if knowledge_base_id is not None:
            await _require_knowledge_base(
                db=db, knowledge_base_id=knowledge_base_id, user_id=user_id, is_superuser=is_superuser
            )
        knowledge = await ai_buddy_knowledge_dao.get_visible(db, pk, user_id=user_id, is_superuser=is_superuser)
        if knowledge is None or (knowledge_base_id is not None and knowledge.knowledge_base_id != knowledge_base_id):
            raise errors.NotFoundError(msg='知识不存在')
        if not knowledge.object_key:
            raise errors.NotFoundError(msg='知识正文不存在')
        knowledge.content = await read_text(db=db, key=knowledge.object_key, storage_id=knowledge.storage_id)
        return knowledge

    @staticmethod
    async def get_list(
        *,
        db: AsyncSession,
        user_id: int,
        title: str | None,
        knowledge_base_id: int | None = None,
        include_content: bool = True,
        is_superuser: bool = False,
    ) -> dict[str, Any]:
        """
        获取知识文档列表

        :param db: 数据库会话
        :param user_id: 当前用户 ID
        :param title: 知识标题
        :param knowledge_base_id: 知识库 ID
        :param include_content: 是否从对象存储读取正文
        :param is_superuser: 是否为后台超级管理员
        :return:
        """
        if knowledge_base_id is not None:
            await _require_knowledge_base(
                db=db, knowledge_base_id=knowledge_base_id, user_id=user_id, is_superuser=is_superuser
            )
        knowledge_select = await ai_buddy_knowledge_dao.get_visible_select(
            db, title, knowledge_base_id, user_id=user_id, is_superuser=is_superuser
        )
        with knowledge_visibility_context(user_id=user_id, is_superuser=is_superuser):
            page_data = await paging_data(db, knowledge_select)
        items = page_data.get('items') or []
        contents = (
            await ai_buddy_object_service.read_texts(
                db=db, targets=[(item.get('storage_id'), item.get('object_key')) for item in items]
            )
            if include_content
            else [''] * len(items)
        )
        for item, content in zip(items, contents, strict=True):
            item['content'] = content
        return page_data

    async def get_source_file(
        self,
        *,
        db: AsyncSession,
        pk: int,
        user_id: int,
        is_superuser: bool = False,
        knowledge_base_id: int | None = None,
    ) -> tuple[bytes, str, str]:
        """
        读取知识原始文件，用于预览图片或下载文档

        :param db: 数据库会话
        :param pk: 知识 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为后台超级管理员
        :param knowledge_base_id: 限定所属知识库 ID
        :return:
        """
        knowledge = await self.get(
            db=db,
            pk=pk,
            user_id=user_id,
            is_superuser=is_superuser,
            knowledge_base_id=knowledge_base_id,
        )
        if not knowledge.source_object_key or knowledge.source_storage_id is None:
            raise errors.NotFoundError(msg='知识原始文件不存在')
        data = await s3_file_service.get_bytes(
            db=db, key=knowledge.source_object_key, storage_id=knowledge.source_storage_id
        )
        return data, knowledge.source_mime_type or 'application/octet-stream', knowledge.source or knowledge.title

    async def _upload_binding(
        self,
        *,
        db: AsyncSession,
        knowledge_base: AIBuddyKnowledgeBase,
        provider_id: int | None,
        model_id: str | None,
    ) -> tuple[AIBuddyKnowledgeIndex | None, AIBuddyProvider | None, int | None, str | None]:
        """上传始终使用已发布的编码器，未升级的旧库沿用原有文档绑定"""
        knowledge_base_id = knowledge_base.id
        version = await ai_buddy_knowledge_index_dao.get_active(db, knowledge_base_id)
        binding = version or knowledge_base
        if version is None:
            latest = await ai_buddy_knowledge_dao.select_models_order(
                db, 'id', 'desc', deleted=0, knowledge_base_id=knowledge_base_id, limit=1
            )
            if latest:
                binding = latest[0]
        if version and version.details.get('deferred'):
            embed_provider_id, embed_model_id = version.provider_id, version.model_id
        else:
            try:
                embed_provider_id, embed_model_id = await self.resolve_embed_binding(
                    db=db, user_id=knowledge_base.user_id, provider_id=binding.provider_id, model_id=binding.model_id
                )
            except (errors.RequestError, errors.NotFoundError):
                if not version:
                    raise
                self._defer_embeddings(version=version)
                embed_provider_id, embed_model_id = version.provider_id, version.model_id
        if (provider_id is not None and provider_id != embed_provider_id) or (model_id and model_id != embed_model_id):
            raise errors.RequestError(msg='上传资料须使用已发布的知识库向量模型')
        if version and version.details.get('deferred'):
            return version, None, embed_provider_id, embed_model_id
        embed_provider = (
            await ai_buddy_provider_dao.get(db, embed_provider_id) if embed_provider_id is not None else None
        )
        if version and version.encoder != await self.encoder_digest(
            provider=embed_provider, model_id=version.model_id, revision=version.revision
        ):
            self._defer_embeddings(version=version)
        return version, embed_provider, embed_provider_id, embed_model_id

    @staticmethod
    def _defer_embeddings(*, version: AIBuddyKnowledgeIndex) -> None:
        """冻结原部署，先写入独立关键词集合，后台只补齐未成功的向量"""
        if version.state != 'queued':
            version.state = 'stale'
        details = dict(version.details)
        details.update(deferred=True, retry_after=timezone.now().timestamp() + 60)
        version.details = details

    async def _index_upload(
        self, *, knowledge: AIBuddyKnowledge, provider: AIBuddyProvider | None, version: AIBuddyKnowledgeIndex | None
    ) -> None:
        """仅已发布的混合版本允许延后向量化，存储或索引写入失败仍然中止上传"""
        if not version:
            await self.index_document(knowledge=knowledge, provider=provider, version=None)
            return
        if not version.details.get('deferred'):
            try:
                chunks, computed, _ = await self.index_document(knowledge=knowledge, provider=provider, version=version)
            except EmbeddingUnavailable:
                self._defer_embeddings(version=version)
            else:
                if version.state == 'ready':
                    version.processed += 1
                    version.chunks += chunks
                    version.computed += computed
                return
        pending = replace(
            version, provider_id=None, model_id=KEYWORD_MODEL_ID, collection=f'{version.collection}_pending'
        )
        await self.index_document(knowledge=knowledge, provider=None, version=pending)

    async def create(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        files: Sequence[UploadFile],
        knowledge_base_id: int,
        title: str | None = None,
        provider_id: int | None = None,
        model_id: str | None = None,
        texts: Mapping[str, str] | None = None,
        allow_server_ocr: bool = False,
        is_superuser: bool = False,
        allow_system: bool = False,
    ) -> None:
        """
        上传并创建知识文档

        :param db: 数据库会话
        :param user_id: 上传用户 ID
        :param files: 知识文件、目录或包含文档的 zip
        :param knowledge_base_id: 知识库 ID
        :param title: 知识标题，仅单个文件时生效，空值使用文件名
        :param provider_id: 向量化供应商 ID
        :param model_id: 向量化模型 ID
        :param texts: 客户端已完成的 OCR 文本，键为文件名或 zip 内路径
        :param allow_server_ocr: 是否允许使用服务端 OCR，仅后台管理入口开启
        :param is_superuser: 是否为超级管理员
        :param allow_system: 后台写入是否允许系统知识库
        :return:
        """
        knowledge_base = await ai_buddy_knowledge_base_dao.lock(db, knowledge_base_id)
        if knowledge_base is None:
            raise errors.NotFoundError(msg='知识库不存在')
        self._assert_can_write_knowledge_base(
            owner_id=knowledge_base.user_id,
            user_id=user_id,
            is_superuser=is_superuser,
            allow_system=allow_system,
        )
        await load_ai_buddy_config(db)
        await ai_buddy_knowledge_index_dao.invalidate(db, knowledge_base_id)
        version, embed_provider, embed_provider_id, embed_model_id = await self._upload_binding(
            db=db, knowledge_base=knowledge_base, provider_id=provider_id, model_id=model_id
        )
        payloads = [(item.filename, await item.read()) for item in files]
        documents = await run_blocking_io(parse_knowledge_uploads, files=payloads, title=title, texts=texts)
        loop = asyncio.get_running_loop()
        ocr_deadline = loop.time() + settings.AI_BUDDY_OCR_TIMEOUT_SECONDS
        storage = await require_storage(db=db)
        for batch in batched(documents, _INDEX_BATCH_SIZE):
            images = [item for doc in batch for item in doc.segments if item.image is not None]
            if images and not allow_server_ocr:
                raise errors.RequestError(msg='图片和扫描页需要客户端先完成 OCR 并提供文本')
            ocr_texts = (
                await self.recognize_images(
                    db=db, images=images, user_id=user_id, is_superuser=is_superuser, ocr_deadline=ocr_deadline
                )
                if images
                else []
            )
            if len(ocr_texts) != len(images):
                raise errors.RequestError(msg='OCR 返回的结果数量与图片数量不一致')
            params = [
                CreateAIBuddyKnowledgeParam(
                    title=doc.title,
                    source=doc.source,
                    knowledge_base_id=knowledge_base_id,
                    file_type=doc.file_type,
                    provider_id=embed_provider_id,
                    model_id=embed_model_id,
                )
                for doc in batch
            ]
            records = await ai_buddy_knowledge_dao.create_many(db, knowledge_base.user_id, params)
            cursor = 0
            for uploaded, knowledge in zip(batch, records, strict=True):
                count = sum(segment.image is not None for segment in uploaded.segments)
                content = (
                    join_ocr_segments(uploaded.segments, ocr_texts[cursor : cursor + count])
                    if count
                    else uploaded.content
                )
                cursor += count
                if not content:
                    raise errors.RequestError(msg='知识内容不能为空')
                key = build_knowledge_key(pk=knowledge.id)
                await put_bytes(storage, key, content.encode())
                if uploaded.source_data:
                    source_key = build_knowledge_source_key(pk=knowledge.id, filename=uploaded.source)
                    await put_bytes(storage, source_key, uploaded.source_data)
                    knowledge.source_object_key = source_key
                    knowledge.source_storage_id = storage.id
                    knowledge.source_mime_type = uploaded.source_mime_type
                    knowledge.source_size = len(uploaded.source_data)
                knowledge.object_key = key
                knowledge.storage_id = storage.id
                # 批量 UPDATE 的 onupdate 时间在内存与 PG 中可能不同，显式固定用于校验切片的修订时间
                knowledge.updated_time = timezone.now()
                knowledge.content = content
            await db.flush()
            await ai_buddy_object_service.sync_knowledge_references(db=db, documents=records, released=False)
            recipe = version.details.get('recipe', 'source') if version else 'source'
            recipes = ('source',) if recipe == 'source' else ('source', recipe)
            pages = [self.page_data(knowledge=row, recipe=key) for row in records for key in recipes]
            await ai_buddy_knowledge_page_dao.save(db, pages)
            for knowledge in records:
                await self._index_upload(knowledge=knowledge, provider=embed_provider, version=version)

    @staticmethod
    async def recognize_images(  # ruff: ignore[complex-structure]
        *, db: AsyncSession, images: Sequence[KnowledgeSegment], user_id: int, is_superuser: bool, ocr_deadline: float
    ) -> list[str]:
        """按上传顺序识别一批图片，所有批次共用请求的 OCR 截止时间"""
        loop = asyncio.get_running_loop()
        backend = resolve_ocr_backend()
        remaining = max(0.0, ocr_deadline - loop.time())
        if backend == AIBuddyOcrBackend.paddleocr:
            ocr_texts = await _run_ocr_in_thread(ocr_images_with_paddleocr, images, timeout=remaining)
        elif backend == AIBuddyOcrBackend.onnx:
            ocr_texts = await _run_ocr_in_thread(ocr_images_with_onnx, images, timeout=remaining)
        elif backend == AIBuddyOcrBackend.mistral:
            ocr_texts = await _run_ocr_in_thread(ocr_images_with_mistral, images, timeout=remaining)
        elif backend == AIBuddyOcrBackend.vision:
            default = await ai_buddy_default_model_service.get_enabled_or_none(db=db, kind=AIBuddyModelKind.chat)
            if default is None:
                raise errors.RequestError(msg='视觉 OCR 需要先配置默认对话模型')
            model = await ai_buddy_model_dao.get_by_model_and_provider(db, default.model_id, default.provider_id)
            if model is None:
                raise errors.RequestError(msg='视觉 OCR 使用的默认对话模型不存在')
            if AIBuddyModelModality.image not in (model.input_modalities or []):
                raise errors.RequestError(msg='视觉 OCR 需要默认对话模型支持图片输入')
            provider = await ai_buddy_provider_dao.get(db, default.provider_id)
            if provider is None or not provider.status:
                raise errors.RequestError(msg='视觉 OCR 使用的默认供应商不可用')
            if not provider.api_key.strip() or not provider.api_host.strip():
                raise errors.RequestError(msg='视觉 OCR 使用的默认供应商缺少接口地址或密钥')

            http_client = build_retry_http_client()

            try:
                adapter = get_provider_adapter(provider.type)
                vision_model = adapter.create_model(
                    model_name=default.model_id,
                    api_key=provider.api_key,
                    base_url=provider.api_host,
                    http_client=http_client,
                )
                capabilities = await assemble_single_turn_capabilities(
                    db=db,
                    adapter=adapter,
                    model=vision_model,
                    forwarded_props=AIBuddyChatForwardedPropsParam(provider_id=provider.id, model_id=model.model_id),
                    invocation=AIBuddyInvocationContext(
                        provider_id=provider.id,
                        provider_type=AIBuddyProviderType(provider.type),
                        provider_name=provider.name,
                        model_pk=model.id,
                        model_id=model.model_id,
                        user_id=user_id,
                        is_superuser=is_superuser,
                        generation_type=AIBuddyChatGenerationType.text,
                    ),
                    usage_source=AIBuddyUsageSource.vision_ocr,
                )
                agent = Agent(
                    vision_model,
                    deps_type=ChatAgentDeps,
                    instructions='提取图片中的全部文字，只返回文字本身，不要解释、翻译或添加说明',
                    output_type=str,
                    capabilities=capabilities,
                )
                remaining = max(0.0, ocr_deadline - loop.time())
                if remaining <= 0:
                    raise errors.RequestError(msg='OCR 处理超时')
                async with asyncio.timeout(remaining):
                    ocr_texts = []
                    for item in images:
                        if not item.image:
                            ocr_texts.append('')
                            continue
                        result = await agent.run(
                            [
                                '请提取文字',
                                BinaryContent(data=item.image, media_type=item.media_type or 'image/png'),
                            ],
                            deps=ChatAgentDeps(user_id=user_id),
                        )
                        ocr_texts.append(str(result.output or '').strip())
            except TimeoutError as exc:
                raise errors.RequestError(msg='OCR 处理超时') from exc
            except errors.BaseExceptionError:
                raise
            except Exception as exc:
                raise errors.RequestError(msg='视觉 OCR 失败，请检查默认对话模型') from exc
            finally:
                if not http_client.is_closed:
                    await http_client.aclose()
        else:
            raise errors.RequestError(msg='OCR 后端无效')
        return ocr_texts

    @staticmethod
    def _assert_can_write_knowledge_base(
        *,
        owner_id: int,
        user_id: int,
        is_superuser: bool,
        allow_system: bool,
    ) -> None:
        """
        校验当前用户是否可写入该知识库

        :param owner_id: 知识库归属用户 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为超级管理员
        :param allow_system: 后台写入是否允许系统知识库
        :return:
        """
        if owner_id == user_id or is_superuser:
            return
        if allow_system and owner_id == SYSTEM_OWNER_USER_ID:
            return
        raise errors.NotFoundError(msg='知识库不存在')

    async def delete(
        self,
        *,
        db: AsyncSession,
        pk: int,
        user_id: int | None = None,
        knowledge_base_id: int | None = None,
        is_superuser: bool = False,
        allow_system: bool = False,
    ) -> int:
        """
        删除知识

        :param db: 数据库会话
        :param pk: 知识 ID
        :param user_id: 当前用户 ID，空则跳过归属校验
        :param knowledge_base_id: 限定所属知识库 ID
        :param is_superuser: 是否为超级管理员
        :param allow_system: 后台写入是否允许系统知识库
        :return:
        """
        if knowledge_base_id is not None:
            await _require_knowledge_base(
                db=db,
                knowledge_base_id=knowledge_base_id,
                user_id=user_id if user_id is not None else SYSTEM_OWNER_USER_ID,
                is_superuser=is_superuser or user_id is None,
            )
        knowledge = (
            await ai_buddy_knowledge_dao.get_visible(db, pk, user_id=user_id, is_superuser=is_superuser)
            if knowledge_base_id is not None and user_id is not None
            else await ai_buddy_knowledge_dao.get(db, pk)
        )
        if knowledge_base_id is not None and (knowledge is None or knowledge.knowledge_base_id != knowledge_base_id):
            raise errors.NotFoundError(msg='知识不存在')
        if knowledge is not None and user_id is not None:
            knowledge_base = await ai_buddy_knowledge_base_dao.get(db, knowledge.knowledge_base_id)
            if knowledge_base is None:
                raise errors.NotFoundError(msg='知识不存在')
            self._assert_can_write_knowledge_base(
                owner_id=knowledge_base.user_id,
                user_id=user_id,
                is_superuser=is_superuser,
                allow_system=allow_system,
            )
        if knowledge is None:
            return 0
        return await self.delete_documents(db=db, documents=[knowledge])

    @staticmethod
    async def delete_documents(*, db: AsyncSession, documents: Sequence[AIBuddyKnowledge]) -> int:
        """
        释放已校验归属的文档引用，批量软删除并清理向量索引

        :param db: 数据库会话
        :param documents: 本批知识文档
        :return:
        """
        if not documents:
            return 0
        base_id = documents[0].knowledge_base_id
        if any(row.knowledge_base_id != base_id for row in documents):
            raise errors.RequestError(msg='只能批量清理同一知识库中的资料')
        if await ai_buddy_knowledge_base_dao.lock(db, base_id) is None:
            return 0
        await ai_buddy_object_service.sync_knowledge_references(db=db, documents=documents, released=True)
        ids = [row.id for row in documents]
        count = await ai_buddy_knowledge_dao.delete(db, ids)
        if not count:
            return 0
        while pages := await ai_buddy_knowledge_page_dao.select_models_order(
            db, 'id', 'asc', knowledge_id__in=ids, deleted=0, limit=128
        ):
            await ai_buddy_object_service.sync_extraction_references(
                db=db, pages=pages, user_id=documents[0].user_id, released=True
            )
            await ai_buddy_knowledge_page_dao.discard(db, [row.id for row in pages])
        await ai_buddy_publication_dao.delete(db, ids)
        await ai_buddy_knowledge_index_dao.invalidate(db, base_id, removed=True)
        versions = await ai_buddy_knowledge_index_dao.get_versions(db, base_id)
        collections = {item.collection for item in versions}
        collections.update(f'{item.collection}_pending' for item in versions if item.details.get('deferred'))
        collections.update(
            knowledge_collection_name(provider_id=row.provider_id, model_id=row.model_id) for row in documents
        )
        for collection in collections:
            try:
                await delete_knowledge_points(knowledge_ids=ids, collection_name=collection)
            except Exception as exc:
                log.warning(f'知识索引删除失败 base_id={base_id}: {exc}')
        return count

    @staticmethod
    def _group_version(*, groups: SearchGroups, version: AIBuddyKnowledgeIndex, mode: str, pk: int) -> None:
        """查询已发布集合，同时覆盖延后向量化的新资料"""
        key = (version.collection, version.provider_id, version.model_id, version.encoder, version.revision, mode)
        groups.setdefault(key, []).append(pk)
        if version.details.get('deferred'):
            pending = (f'{version.collection}_pending', None, KEYWORD_MODEL_ID, 'keywords-v1', '', mode)
            groups.setdefault(pending, []).append(pk)

    async def _search_scopes(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        base_id: int | None,
        scope: AIBuddyKnowledgeScope,
    ) -> AsyncIterator[tuple[SearchGroups, bool]]:
        """版本索引按库过滤，旧集合按文档游标过渡，限制单次过滤条件数量"""
        before_id = None
        while bases := await ai_buddy_knowledge_dao.get_search_bases(
            db, user_id=user_id, before_id=before_id, base_id=base_id
        ):
            before_id = bases[-1][0]
            groups: SearchGroups = {}
            scoped = {}
            modes = {}
            for pk, version, restricted, mode in bases:
                modes[pk] = mode or 'standard'
                if version is None or restricted:
                    scoped[pk] = version
                else:
                    self._group_version(groups=groups, version=version, mode=modes[pk], pk=pk)
            if groups:
                yield groups, False
            cursor = None
            while scoped and (
                page := await ai_buddy_knowledge_dao.get_scoped_page(
                    db, user_id=user_id, base_ids=list(scoped), before_id=cursor, scope=scope
                )
            ):
                cursor = page[-1][0]
                groups = {}
                for doc_id, pk, provider_id, model_id in page:
                    version = scoped[pk]
                    if version:
                        self._group_version(groups=groups, version=version, mode=modes[pk], pk=doc_id)
                    else:
                        name = knowledge_collection_name(provider_id=provider_id, model_id=model_id)
                        key = (name, provider_id, model_id, None, '', modes[pk])
                        groups.setdefault(key, []).append(doc_id)
                yield groups, True

    @staticmethod
    async def employee_conditions(
        *, db: AsyncSession, user_id: int, query: str, conditions: dict[str, str] | None
    ) -> dict[str, str]:
        """只有明确的本部门指代才补全当前部门，不覆盖员工已给出的业务条件"""
        result = dict(conditions or {})
        if '部门' not in result and len(result) < 8 and refers_to_department(query):
            dept = await ai_buddy_knowledge_dao.get_employee_department(db, user_id)
            if dept:
                result['部门'] = dept
        return result

    async def search(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        query: str,
        top_k: int | None = None,
        base_id: int | None = None,
        conditions: dict[str, str] | None = None,
        effective_on: date | None = None,
        rewrites: Sequence[str] = (),
        expand_context: bool = False,
    ) -> list[KnowledgeHit]:
        """按当前员工权限检索已发布版本"""
        keyword = query.strip()
        if not keyword:
            return []
        await load_ai_buddy_config(db)
        limit = min(top_k if top_k is not None else settings.AI_BUDDY_RAG_TOP_K, 100)
        if limit <= 0:
            return []
        scope = AIBuddyKnowledgeScope(on=effective_on or timezone.now().date(), conditions=conditions or {})
        variants = query_variants(keyword, rewrites)
        keyword = ' '.join([keyword, *(f'{key}={value}' for key, value in scope.conditions.items() if key != '部门')])
        vectors = {}
        candidates = []
        with knowledge_visibility_context(user_id=user_id):
            async for groups, by_document in self._search_scopes(db=db, user_id=user_id, base_id=base_id, scope=scope):
                candidates.extend(
                    await self._search_groups(
                        db=db,
                        user_id=user_id,
                        groups=groups,
                        scope=scope,
                        by_document=by_document,
                        keyword=keyword,
                        variants=variants,
                        vectors=vectors,
                        limit=limit,
                    )
                )
                candidates = sorted(candidates, key=lambda x: x.score, reverse=True)[: limit * 4]
        await self._rerank(keyword=keyword, candidates=candidates)
        hits = []
        seen = set()
        for candidate in candidates:
            if candidate.knowledge_id not in seen:
                hits.append(candidate)
                seen.add(candidate.knowledge_id)
                if len(hits) == limit:
                    break
        if expand_context and hits:
            neighbors = await adjacent_passages(hits)
            return [
                replace(
                    hit,
                    before=neighbors.get((hit.knowledge_id, hit.chunk_index - 1), '')[-600:],
                    after=neighbors.get((hit.knowledge_id, hit.chunk_index + 1), '')[:800],
                )
                for hit in hits
            ]
        return hits

    @staticmethod
    async def _rerank(*, keyword: str, candidates: list[KnowledgeHit]) -> None:
        """精细检索在重排模型不可用时保留融合排名"""
        precise = [(i, c) for i, c in enumerate(candidates) if c.precise][:32]
        if not precise:
            return
        try:
            scores = await run_blocking_compute(
                rerank_scores, rerank_query(keyword), [f'{c.title}\n{c.content}' for _, c in precise]
            )
        except Exception as exc:
            log.warning(f'重排不可用，保留混合检索结果: {type(exc).__name__}')
            return
        for (i, hit), score in zip(precise, scores, strict=True):
            candidates[i] = replace(hit, score=hit.score * 0.5 + score * 0.15)
        candidates.sort(key=lambda c: c.score, reverse=True)

    async def _search_groups(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        keyword: str,
        variants: tuple[str, ...],
        limit: int,
        groups: SearchGroups,
        scope: AIBuddyKnowledgeScope,
        by_document: bool,
        vectors: dict[tuple[int | None, str | None, str | None], list[float]],
    ) -> list[KnowledgeHit]:
        """批量校验供应商，查询向量按编码器复用，版本集合可降级为关键词查询"""
        semantic = [key for key in groups if key[5] != 'fast' or key[3] is None]
        ids = list({key[1] for key in semantic if key[1] is not None})
        providers = {item.id: item for item in await ai_buddy_provider_dao.get_by_ids(db, ids)} if ids else {}
        remote = {(key[1], key[2]) for key in semantic if key[1] is not None and key[2]}
        models = await ai_buddy_model_dao.get_by_bindings(db, remote) if remote else {}
        points = []
        for (name, provider_id, model_id, encoder, revision, mode), ids_in_group in groups.items():
            key = provider_id, model_id, encoder
            lexical_only = (mode == 'fast' and encoder is not None) or encoder == 'keywords-v1'
            if key not in vectors and not lexical_only:
                vectors[key] = []
                provider = providers.get(provider_id)
                model = models.get((provider_id, model_id))
                try:
                    if provider_id is not None and (
                        not provider or not provider.status or not model or not model.status
                    ):
                        raise ValueError('供应商或模型不可用')
                    if encoder and encoder != await self.encoder_digest(
                        provider=provider, model_id=model_id or '', revision=revision
                    ):
                        raise ValueError('向量模型部署发生变化')
                    vector = await self._embed_texts(
                        db=db, texts=[keyword], provider=provider, provider_id=provider_id, model_id=model_id
                    )
                    vectors[key] = vector[0]
                except Exception as exc:
                    log.warning(f'知识查询向量不可用，跳过该语义分支: {type(exc).__name__}')
            results = await search_knowledge_points(
                query_vector=[] if lexical_only else vectors[key],
                limit=limit * 4,
                collection_name=name,
                ids=ids_in_group,
                by_document=by_document,
                keyword=keyword if encoder else None,
                variants=variants if encoder else (),
            )
            points.extend({**item, 'collection': name, 'precise': mode == 'precise'} for item in results)
        return await self._visible_hits(db=db, points=points, user_id=user_id, scope=scope)

    async def _visible_hits(
        self,
        *,
        db: AsyncSession,
        points: list[dict[str, Any]],
        user_id: int,
        scope: AIBuddyKnowledgeScope,
    ) -> list[KnowledgeHit]:
        """在交付给模型前再次批量核对权限、文档修订与发布版本"""
        ids = list({p['knowledge_id'] for p in points if type(p.get('knowledge_id')) is int})
        visible = {}
        for batch in batched(ids, 200):
            rows = await ai_buddy_knowledge_dao.get_search_documents(db, user_id=user_id, ids=list(batch), scope=scope)
            visible.update({doc.id: (doc, collection, pub) for doc, collection, pub in rows})
        hits = []
        for point in points:
            pair = visible.get(point.get('knowledge_id'))
            if not pair:
                continue
            doc, collection, pub = pair
            if collection:
                if point.get('base_id') != doc.knowledge_base_id or point.get('stamp') != self.document_stamp(
                    knowledge=doc
                ):
                    continue
            else:
                collection = knowledge_collection_name(provider_id=doc.provider_id, model_id=doc.model_id)
            if point['collection'] in (collection, f'{collection}_pending'):
                labels = pub.conditions if pub and pub.conditions else {}
                hits.append(
                    KnowledgeHit(
                        knowledge_id=doc.id,
                        title=doc.title,
                        source=doc.source,
                        content=self._evidence(knowledge=doc, publication=pub, content=str(point.get('content') or '')),
                        score=point['score'] + (0.03 if scope.conditions.keys() & labels.keys() else 0.0),
                        precise=point['precise'],
                        chunk_index=point.get('chunk_index', 0),
                        collection=point['collection'],
                        stamp=point.get('stamp') or '',
                        conditions=tuple(labels.items()),
                    )
                )
        return hits


ai_buddy_knowledge_service: AIBuddyKnowledgeService = AIBuddyKnowledgeService()
