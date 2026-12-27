import asyncio
import uuid

from collections.abc import Sequence
from datetime import timedelta
from hashlib import sha256
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.common.log import log
from backend.core.conf import settings
from backend.database.db import async_db_session
from backend.plugin.ai_buddy.crud.crud_knowledge import ai_buddy_knowledge_dao, knowledge_visibility_context
from backend.plugin.ai_buddy.crud.crud_knowledge_base import ai_buddy_knowledge_base_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_index import ai_buddy_knowledge_index_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_page import ai_buddy_knowledge_page_dao
from backend.plugin.ai_buddy.crud.crud_knowledge_strategy import (
    ai_buddy_knowledge_strategy_dao,
)
from backend.plugin.ai_buddy.crud.crud_provider import ai_buddy_provider_dao
from backend.plugin.ai_buddy.enums import AIBuddyModelKind
from backend.plugin.ai_buddy.model import (
    AIBuddyKnowledge,
    AIBuddyKnowledgeBase,
    AIBuddyKnowledgeIndex,
    AIBuddyKnowledgePage,
    AIBuddyProvider,
)
from backend.plugin.ai_buddy.schema.knowledge_base import (
    AIBuddyKnowledgeIndexParam,
    GetAIBuddyKnowledgeIndexDetail,
    GetAIBuddyKnowledgeIndexesDetail,
)
from backend.plugin.ai_buddy.service.default_model_service import ai_buddy_default_model_service
from backend.plugin.ai_buddy.service.knowledge_service import ai_buddy_knowledge_service
from backend.plugin.ai_buddy.service.knowledge_strategy_service import ai_buddy_knowledge_strategy_service
from backend.plugin.ai_buddy.service.object_service import ai_buddy_object_service
from backend.plugin.ai_buddy.utils.blocking_io import run_blocking_io
from backend.plugin.ai_buddy.utils.dynamic_config import load_ai_buddy_config
from backend.plugin.ai_buddy.utils.knowledge_ocr import join_ocr_segments, ocr_onnx_revision
from backend.plugin.ai_buddy.utils.knowledge_parser import parse_knowledge_uploads
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID
from backend.plugin.ai_buddy.utils.qdrant_store import clear_index, count_index_points, get_index_coverage
from backend.plugin.s3.model import S3Storage
from backend.plugin.s3.utils.file_ops import get_bytes, normalize_object_key, put_bytes
from backend.plugin.s3.utils.text_store import require_storage
from backend.utils.timezone import timezone

type IndexPage = Sequence[tuple[AIBuddyKnowledge, S3Storage | None, S3Storage | None, AIBuddyKnowledgePage | None]]


class AIBuddyKnowledgeIndexService:
    """知识库索引方案、发布与增量准备"""

    @staticmethod
    async def _processing_recipe(*, db: AsyncSession) -> dict[str, str]:
        """标记会改变正文的部署配置，API 密钥不参与版本计算"""
        parser = settings.AI_BUDDY_DOCUMENT_EXTRACT_BACKEND
        ocr = settings.AI_BUDDY_OCR_BACKEND
        deployment = None
        if ocr == 'onnx':
            deployment = await run_blocking_io(ocr_onnx_revision)
        elif ocr == 'vision':
            model = await ai_buddy_default_model_service.get_enabled_or_none(db=db, kind=AIBuddyModelKind.chat)
            if not model:
                raise errors.RequestError(msg='视觉 OCR 需要默认对话模型')
            provider = await ai_buddy_provider_dao.get(db, model.provider_id)
            if not provider:
                raise errors.RequestError(msg='视觉 OCR 供应商不可用')
            deployment = (model.provider_id, model.model_id, provider.api_host)
        endpoints = tuple(getattr(settings, f'AI_BUDDY_{name.upper()}_API_URL', '') for name in (parser, ocr))
        digest = sha256(repr(('extract-v2', parser, ocr, deployment, endpoints)).encode()).hexdigest()
        return {'recipe': digest, 'ocr': ocr, 'parser': parser}

    async def plan(self, *, db: AsyncSession, base: AIBuddyKnowledgeBase, revision: str = '') -> AIBuddyKnowledgeIndex:
        """解析一次默认值并冻结实际部署，形成可复用的索引方案"""
        provider_id, model_id = await ai_buddy_knowledge_service.resolve_embed_binding(
            db=db, user_id=base.user_id, provider_id=base.provider_id, model_id=base.model_id
        )
        if not model_id:
            raise errors.RequestError(msg='未配置向量模型')
        provider = await ai_buddy_provider_dao.get(db, provider_id) if provider_id is not None else None
        if provider_id is not None and provider is None:
            raise errors.RequestError(msg='向量化供应商不可用')
        revision = revision.strip() if provider else ''
        encoder = await ai_buddy_knowledge_service.encoder_digest(
            provider=provider, model_id=model_id, revision=revision
        )
        chars = settings.AI_BUDDY_RAG_CHUNK_CHARS
        overlap = settings.AI_BUDDY_RAG_CHUNK_OVERLAP
        if not 0 <= overlap < chars:
            raise errors.RequestError(msg='切片重叠长度须小于切片长度')
        options = await ai_buddy_knowledge_strategy_service.get(db=db, pk=base.id)
        details = {'scenario': options.scenario, 'recipe': 'source'}
        if options.reparse:
            details.update(await self._processing_recipe(db=db))
        identity = ('hybrid-v1', encoder, chars, overlap)
        if options.scenario != 'general' or options.reparse:
            identity = (*identity, 'sections-v1', options.scenario, details['recipe'])
        digest = sha256(repr(identity).encode()).hexdigest()[:32]
        prefix = settings.AI_BUDDY_QDRANT_COLLECTION.strip() or 'ai_buddy_knowledge'
        return AIBuddyKnowledgeIndex(
            knowledge_base_id=base.id,
            provider_id=provider_id,
            model_id=model_id,
            revision=revision,
            encoder=encoder,
            chunk_chars=chars,
            overlap=overlap,
            collection=f'{prefix}_v1_{digest}',
            details=details,
        )

    @staticmethod
    async def validate_encoder(
        *,
        db: AsyncSession,
        base: AIBuddyKnowledgeBase,
        version: AIBuddyKnowledgeIndex,
    ) -> AIBuddyProvider | None:
        await ai_buddy_knowledge_service.resolve_embed_binding(
            db=db, user_id=base.user_id, provider_id=version.provider_id, model_id=version.model_id
        )
        provider = await ai_buddy_provider_dao.get(db, version.provider_id) if version.provider_id is not None else None
        if version.encoder != await ai_buddy_knowledge_service.encoder_digest(
            provider=provider, model_id=version.model_id, revision=version.revision
        ):
            raise errors.RequestError(msg='向量模型部署已变化，请重新准备新版本')
        return provider

    async def get(
        self, *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool, revision: str = ''
    ) -> GetAIBuddyKnowledgeIndexesDetail:
        base = await ai_buddy_knowledge_service.get_managed_base(
            db=db, pk=pk, user_id=user_id, is_superuser=is_superuser
        )
        await load_ai_buddy_config(db)
        try:
            candidate = await self.plan(db=db, base=base, revision=revision)
        except (errors.RequestError, errors.NotFoundError):
            candidate = None
        versions = await ai_buddy_knowledge_index_dao.get_versions(db, pk)
        return GetAIBuddyKnowledgeIndexesDetail(
            documents=await ai_buddy_knowledge_dao.count_by_base(db, pk),
            matching_version_id=next(
                (row.id for row in versions if candidate and row.collection == candidate.collection), None
            ),
            temporary_storage=settings.AI_BUDDY_QDRANT_URL.strip() in ('', ':memory:'),
            model_id=candidate.model_id if candidate else None,
            plan=candidate.collection if candidate else None,
            scenario=candidate.details.get('scenario', 'general') if candidate else 'general',
            reparse=bool(candidate and candidate.details.get('ocr')),
            chunk_chars=settings.AI_BUDDY_RAG_CHUNK_CHARS,
            overlap=settings.AI_BUDDY_RAG_CHUNK_OVERLAP,
            versions=[GetAIBuddyKnowledgeIndexDetail.model_validate(row) for row in versions],
        )

    async def _resolve_target(
        self,
        *,
        db: AsyncSession,
        base: AIBuddyKnowledgeBase,
        versions: Sequence[AIBuddyKnowledgeIndex],
        obj: AIBuddyKnowledgeIndexParam,
    ) -> AIBuddyKnowledgeIndex:
        """用预览标识防止准备错误方案，版本 ID 仅在当前库中有效"""
        if obj.version_id is None:
            if obj.action not in ('prepare', 'estimate'):
                raise errors.RequestError(msg='请选择索引版本')
            candidate = await self.plan(db=db, base=base, revision=obj.revision)
            if obj.plan != candidate.collection:
                raise errors.ConflictError(msg='候选配置已变化，请刷新预览')
            target = next((v for v in versions if v.collection == candidate.collection), None)
            if target is None:
                if len(versions) >= 32:
                    raise errors.RequestError(msg='请先释放不再使用的索引版本')
                target = candidate
                target.state = 'stale'
                await ai_buddy_knowledge_index_dao.add(db, target)
        else:
            target = next((v for v in versions if v.id == obj.version_id), None)
            if target is None:
                raise errors.NotFoundError(msg='索引版本不存在')

        return target

    @staticmethod
    async def _publish(
        *,
        db: AsyncSession,
        target: AIBuddyKnowledgeIndex,
        versions: Sequence[AIBuddyKnowledgeIndex],
    ) -> None:
        """在知识库锁下核对当前覆盖后原子切换"""
        if target.active:
            return
        if target.state != 'ready' or target.details.get('deferred'):
            raise errors.ConflictError(msg='只能发布已完整准备的版本')
        pk = target.knowledge_base_id
        if target.processed != await ai_buddy_knowledge_dao.count_by_base(db, pk) or (
            target.chunks != await count_index_points(base_id=pk, collection_name=target.collection)
        ):
            raise errors.ConflictError(msg='索引覆盖发生变化，请重新准备')
        for row in versions:
            if row.active:
                row.active = False
                row.details = {**row.details, 'retired_at': timezone.now().timestamp()}
        await db.flush()
        target.active = True
        target.details = {**target.details, 'published_at': timezone.now().timestamp()}

    async def update(
        self, *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool, obj: AIBuddyKnowledgeIndexParam
    ) -> None:
        """只响应显式操作，发布只切换版本，不调用文档向量接口"""
        base = await ai_buddy_knowledge_service.get_managed_base(
            db=db, pk=pk, user_id=user_id, is_superuser=is_superuser, lock=True
        )
        await load_ai_buddy_config(db)
        versions = await ai_buddy_knowledge_index_dao.get_versions(db, pk)
        target = await self._resolve_target(db=db, base=base, versions=versions, obj=obj)
        running = target.state in ('queued', 'building')
        if obj.action in ('pin', 'unpin', 'cancel', 'discard'):
            await self._manage_version(db=db, base=base, target=target, versions=versions, action=obj.action)
            return
        if running:
            if target.details.get('job') != obj.action:
                raise errors.ConflictError(msg='请等待当前任务完成或先取消任务')
            return
        await self.validate_encoder(db=db, base=base, version=target)
        if obj.action == 'publish':
            await self._publish(db=db, target=target, versions=versions)
            return
        options = await ai_buddy_knowledge_strategy_service.get(db=db, pk=pk)
        if target.details.get('ocr') and not is_superuser and obj.action == 'prepare':
            raise errors.ForbiddenError(msg='存量解析需要平台管理员权限')
        pricing = options.model_dump(mode='json', include={'currency', 'unit', 'price_per_million', 'price_per_page'})
        self._enqueue(target=target, versions=versions, job=obj.action, pricing=pricing)

    async def _manage_version(
        self,
        *,
        db: AsyncSession,
        base: AIBuddyKnowledgeBase,
        target: AIBuddyKnowledgeIndex,
        versions: Sequence[AIBuddyKnowledgeIndex],
        action: str,
    ) -> None:
        """管理任务租约和版本保留状态"""
        running = target.state in ('queued', 'building')
        if action in ('pin', 'unpin'):
            if running:
                raise errors.ConflictError(msg='请在准备完成后固定版本')
            target.details = {**target.details, 'pinned': action == 'pin'}
            return
        if action == 'cancel':
            if running or (target.active and target.details.get('retry_after')):
                target.state, target.token, target.lease_until = 'stale', None, None
                details = dict(target.details)
                details.pop('retry_after', None)
                target.details = details
            return
        if action == 'discard':
            if target.active or running or target.details.get('pinned'):
                raise errors.ConflictError(msg='使用中、固定或准备中的索引不可释放')
            await self._discard(db=db, base=base, target=target, versions=versions)
            return

    @staticmethod
    def _enqueue(
        *, target: AIBuddyKnowledgeIndex, versions: Sequence[AIBuddyKnowledgeIndex], job: str, pricing: dict[str, Any]
    ) -> None:
        """每个库只准备一个候选，估算不改已有版本数据"""
        if any(row.state in ('queued', 'building') for row in versions):
            raise errors.ConflictError(msg='已有准备任务，请等待完成或先取消')
        if job == 'estimate' and (target.active or target.state == 'ready'):
            raise errors.ConflictError(msg='已就绪或使用中的版本无需重新计算')
        target.state = 'queued'
        target.cursor = target.token = target.lease_until = None
        target.processed = target.chunks = target.computed = 0
        details = {**target.details, 'job': job}
        details.pop('error', None)
        details.pop('cost', None)
        details.update(pricing=pricing, units=0, pages=0, unpriced=0)
        target.details = details

    @staticmethod
    async def _discard(
        *,
        db: AsyncSession,
        base: AIBuddyKnowledgeBase,
        target: AIBuddyKnowledgeIndex,
        versions: Sequence[AIBuddyKnowledgeIndex],
    ) -> None:
        """释放本库版本，最后一个使用该提取方案的版本移除后才释放派生正文"""
        recipe = target.details.get('recipe', 'source')
        if recipe != 'source' and not any(v.id != target.id and v.details.get('recipe') == recipe for v in versions):
            while pages := await ai_buddy_knowledge_page_dao.select_models_order(
                db, 'id', 'asc', knowledge_base_id=base.id, recipe=recipe, deleted=0, limit=128
            ):
                await ai_buddy_object_service.sync_extraction_references(
                    db=db, pages=pages, user_id=base.user_id, released=True
                )
                await ai_buddy_knowledge_page_dao.discard(db, [page.id for page in pages])
        await clear_index(collection_name=target.collection, base_id=base.id)
        if target.details.get('deferred'):
            await clear_index(collection_name=f'{target.collection}_pending', base_id=base.id)
        await ai_buddy_knowledge_index_dao.delete(db, base.id, target.id)

    async def cleanup(self) -> None:
        """每次只处理一个启用保留期的库，保留当前、最近使用过的版本以及固定版本"""
        now = timezone.now().timestamp()
        async with async_db_session.begin() as db:
            policy = await ai_buddy_knowledge_strategy_dao.claim_cleanup(db, now)
            if not policy:
                return
            policy.cleanup_after = now + 3600
            pk = policy.knowledge_base_id
        async with async_db_session.begin() as db:
            base = await ai_buddy_knowledge_base_dao.lock(db, pk)
            options = await ai_buddy_knowledge_strategy_service.get(db=db, pk=pk)
            if not base or not options.keep_days:
                return
            versions = await ai_buddy_knowledge_index_dao.get_versions(db, pk)
            previous = max(
                (v for v in versions if not v.active and v.details.get('retired_at')),
                default=None,
                key=lambda v: v.details['retired_at'],
            )
            for row in reversed(versions):
                if row.active or row is previous or row.details.get('pinned') or row.state in ('queued', 'building'):
                    continue
                last = (row.updated_time or row.created_time).timestamp()
                if now - last > options.keep_days * 86400:
                    await self._discard(db=db, base=base, target=row, versions=versions)
                    break

    async def run_worker(self) -> None:
        """每次领取一个批次，进程重启后接管过期任务"""
        while True:
            try:
                if await self.process_batch():
                    continue
                await self.cleanup()
            except Exception:
                log.exception('知识库索引任务调度异常')
            await asyncio.sleep(5)

    async def _schedule_repair(self, *, db: AsyncSession) -> bool:
        """仅在空闲时为在用版本补向量，连续失败后暂停并保留关键词检索"""
        pk = await ai_buddy_knowledge_index_dao.lock_retry_base(db)
        if pk is None:
            return False
        versions = await ai_buddy_knowledge_index_dao.get_versions(db, pk)
        target = next((v for v in versions if v.active and v.details.get('deferred')), None)
        if not target or any(v.state in ('queued', 'building') for v in versions):
            return False
        options = await ai_buddy_knowledge_strategy_service.get(db=db, pk=pk)
        pricing = options.model_dump(mode='json', include={'currency', 'unit', 'price_per_million', 'price_per_page'})
        self._enqueue(target=target, versions=versions, job='repair', pricing=pricing)
        details = dict(target.details)
        attempt = details.get('attempts', 0) + 1
        details['attempts'] = attempt
        if attempt < 5:
            details['retry_after'] = timezone.now().timestamp() + min(3600, 60 * 3**attempt)
        else:
            details.pop('retry_after', None)
        target.details = details
        return True

    async def process_batch(self) -> bool:
        """短事务领取和确认批次，存储读取和模型请求在事务外执行"""
        async with async_db_session.begin() as db:
            version = await ai_buddy_knowledge_index_dao.lock_pending(db)
            if version is None:
                return await self._schedule_repair(db=db)
            if version.details.get('job') not in ('estimate', 'prepare', 'repair'):
                version.state = 'stale'
                version.token = version.lease_until = None
                return True
            token = uuid.uuid4().hex
            version.state = 'building'
            version.token = token
            version.lease_until = timezone.now() + timedelta(minutes=15)
            pk = version.id

        try:
            async with asyncio.timeout(840):
                with knowledge_visibility_context(user_id=SYSTEM_OWNER_USER_ID, is_superuser=True):
                    await self._prepare_batch(version=version, token=token)
        except Exception as exc:
            log.error(f'知识库索引准备失败 version_id={pk}, error={type(exc).__name__}')
            async with async_db_session.begin() as db:
                current = await ai_buddy_knowledge_index_dao.lock_batch(db, pk, token)
                if current:
                    current.state, current.token, current.lease_until = 'failed', None, None
                    current.details = {
                        **current.details,
                        'error': getattr(exc, 'msg', None)
                        if isinstance(exc, errors.BaseExceptionError)
                        else '请检查模型、文档存储和服务日志',
                    }
        return True

    async def _prepare_batch(self, *, version: AIBuddyKnowledgeIndex, token: str) -> None:
        base_id = version.knowledge_base_id
        details = dict(version.details)
        job = details['job']
        if 'pricing' not in details:
            details.update(job=job, units=0, pages=0, unpriced=0, pricing={'currency': 'CNY', 'unit': 'characters'})
        recipe = details.get('recipe', 'source')
        limit = 3 if recipe != 'source' else 16
        async with async_db_session() as db:
            await load_ai_buddy_config(db)
            base = await ai_buddy_knowledge_base_dao.get(db, base_id)
            if not base:
                raise errors.NotFoundError(msg='知识库已删除')
            with knowledge_visibility_context(user_id=base.user_id, is_superuser=base.user_id == SYSTEM_OWNER_USER_ID):
                provider = await self.validate_encoder(db=db, base=base, version=version)
            versions = await ai_buddy_knowledge_index_dao.get_versions(db, base_id)
            reuse = next((v.collection for v in versions if v.encoder == version.encoder and v.id != version.id), None)
            page = await ai_buddy_knowledge_dao.get_index_page(
                db, base_id=base_id, before_id=version.cursor, limit=limit, recipe=recipe
            )
            default = await require_storage(db=db) if any(doc.storage_id is None for doc, _, _, _ in page) else None

        chunks, pending, new_pages = await self._load_page(page=page, default=default, version=version, details=details)
        if new_pages:
            async with async_db_session.begin() as db:
                current = await ai_buddy_knowledge_index_dao.lock_batch(db, version.id, token)
                if not current:
                    return
                stored = await ai_buddy_knowledge_page_dao.save(db, new_pages)
                await ai_buddy_object_service.sync_extraction_references(
                    db=db, pages=stored, user_id=base.user_id, released=False
                )
                current.details = dict(details)
        computed = 0
        for doc in pending:
            total, fresh, units = await ai_buddy_knowledge_service.index_document(
                knowledge=doc,
                provider=provider,
                version=version,
                reuse=reuse,
                estimate=job == 'estimate',
                unit=details['pricing']['unit'],
            )
            chunks += total
            computed += fresh
            details['units'] += units
        complete = len(page) < limit
        details['cost'] = ai_buddy_knowledge_strategy_service.cost(details=details, local=version.provider_id is None)
        await self._finish_batch(
            version=version,
            token=token,
            page=page,
            chunks=chunks,
            computed=computed,
            details=details,
            complete=complete,
        )

    @staticmethod
    async def _finish_batch(
        *,
        version: AIBuddyKnowledgeIndex,
        token: str,
        page: IndexPage,
        chunks: int,
        computed: int,
        details: dict[str, Any],
        complete: bool,
    ) -> None:
        """确认批次仍持有租约后再释放临时关键词索引和更新进度"""
        job = details['job']
        async with async_db_session.begin() as db:
            current = await ai_buddy_knowledge_index_dao.lock_batch(db, version.id, token)
            if not current:
                return
            if complete and job in ('repair', 'prepare') and details.get('deferred'):
                await clear_index(collection_name=f'{version.collection}_pending', base_id=version.knowledge_base_id)
                for key in ('deferred', 'retry_after', 'attempts'):
                    details.pop(key, None)
            current.processed += len(page)
            current.chunks += chunks
            current.computed += computed
            if page:
                current.cursor = page[-1][0].id
            current.details = details
            current.token = current.lease_until = None
            current.state = 'queued'
            if complete:
                current.state = 'estimated' if job == 'estimate' else 'ready'

    async def _load_page(
        self, *, page: IndexPage, default: S3Storage | None, version: AIBuddyKnowledgeIndex, details: dict[str, Any]
    ) -> tuple[int, list[AIBuddyKnowledge], list[dict[str, Any]]]:
        """按缺口读取正文，先保存解析结果，后续向量请求失败重试时无需再做 OCR"""
        job = details['job']
        recipe = details.get('recipe', 'source')
        stamps = {doc.id: ai_buddy_knowledge_service.document_stamp(knowledge=doc) for doc, _, _, _ in page}
        coverage = await get_index_coverage(collection_name=version.collection, stamps=stamps)
        missing = [
            (doc, original)
            for doc, _, original, cached in page
            if recipe != 'source'
            and doc.file_type not in ('txt', 'md')
            and (not cached or cached.stamp != stamps[doc.id])
        ]
        if missing and job == 'repair':
            raise errors.RequestError(msg='补齐向量前请由管理员重新准备缺少解析结果的文档')
        if missing and job != 'estimate':
            await self._extract_batch(missing=missing, details=details)
        sources = {doc.id for doc, _ in missing}
        pending = []
        new_pages = []
        for doc, storage, _, cached in page:
            if cached and cached.stamp != stamps[doc.id]:
                cached = None
            if doc.id in coverage and cached:
                continue
            coverage.pop(doc.id, None)
            storage = default if doc.storage_id is None else storage
            if not doc.object_key or not storage:
                raise errors.NotFoundError(msg='知识正文对象不存在')
            key = cached.object_key if cached else None
            if doc.id in sources:
                if job == 'estimate':
                    details['unpriced'] += 1
                    continue
                key = f'ai_buddy_knowledge/{doc.id}/extract/{recipe}/{stamps[doc.id]}.md'
                await put_bytes(storage, key, doc.content.encode())
            else:
                doc.content = (await get_bytes(storage, normalize_object_key(key or doc.object_key))).decode()
            if not cached and job != 'estimate':
                new_pages.append(
                    ai_buddy_knowledge_service.page_data(
                        knowledge=doc, recipe=recipe, object_key=key, storage_id=storage.id if key else None
                    )
                )
            pending.append(doc)
        return sum(coverage.values()), pending, new_pages

    async def _extract_batch(
        self, *, missing: list[tuple[AIBuddyKnowledge, S3Storage | None]], details: dict[str, Any]
    ) -> None:
        """按批确认解析环境并共用一次视觉模型配置，按原件顺序回填识别结果"""
        async with async_db_session() as db:
            if details['recipe'] != (await self._processing_recipe(db=db))['recipe']:
                raise errors.RequestError(msg='文档处理配置已经改变，请重新预览候选方案')
        parsed = []
        images = []
        for doc, original in missing:
            if not doc.source_object_key or not original or not doc.source:
                raise errors.NotFoundError(msg='缺少原始文件，不能重新解析')
            data = await get_bytes(original, normalize_object_key(doc.source_object_key))
            documents = await run_blocking_io(parse_knowledge_uploads, files=[(doc.source, data)], title=doc.title)
            if len(documents) != 1:
                raise errors.RequestError(msg='原件无法对应唯一文档')
            item = documents[0]
            start = len(images)
            images.extend(segment for segment in item.segments if segment.image)
            parsed.append((doc, item, start, len(images)))
            if details.get('parser') not in ('native', 'markitdown') and doc.file_type != 'image':
                details['unpriced'] += 1
        texts = []
        if images:
            user_id = missing[0][0].user_id
            deadline = asyncio.get_running_loop().time() + settings.AI_BUDDY_OCR_TIMEOUT_SECONDS
            async with async_db_session() as db:
                texts = await ai_buddy_knowledge_service.recognize_images(
                    db=db,
                    images=images,
                    user_id=user_id,
                    is_superuser=user_id == SYSTEM_OWNER_USER_ID,
                    ocr_deadline=deadline,
                )
            if len(texts) != len(images):
                raise errors.RequestError(msg='OCR 结果页数不一致')
            details['pages'] += len(images)
        for doc, item, start, end in parsed:
            if start != end and not any(text.strip() for text in texts[start:end]):
                raise errors.RequestError(msg='OCR 结果为空')
            doc.content = join_ocr_segments(item.segments, texts[start:end]) if start != end else item.content


ai_buddy_knowledge_index_service = AIBuddyKnowledgeIndexService()
