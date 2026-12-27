import operator
import re
import unicodedata
import uuid

from collections import Counter
from collections.abc import Sequence
from hashlib import sha256
from itertools import batched
from typing import Any
from zlib import crc32

from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    Range,
    SparseVector,
    SparseVectorParams,
    VectorParams,
)

from backend.core.conf import settings
from backend.plugin.ai_buddy.dataclasses import KnowledgeHit
from backend.plugin.ai_buddy.utils.knowledge_retrieval import evidence_codes

KEYWORD_MODEL_ID = '__keyword_only__'


_POINT_NS = uuid.UUID('6b0c0c5e-2f3a-4d7e-9c11-8a1b4e6d7f20')
_client: AsyncQdrantClient | None = None


def _is_memory_qdrant() -> bool:
    """判断 Qdrant 是否使用内存模式"""
    url = settings.AI_BUDDY_QDRANT_URL.strip()
    return not url or url == ':memory:'


def _get_qdrant_client() -> AsyncQdrantClient:
    """获取 Qdrant 客户端，空地址时使用内存实例"""
    global _client
    if _client is not None:
        return _client
    if _is_memory_qdrant():
        _client = AsyncQdrantClient(location=':memory:')
    else:
        api_key = settings.AI_BUDDY_QDRANT_API_KEY.strip() or None
        _client = AsyncQdrantClient(url=settings.AI_BUDDY_QDRANT_URL.strip(), api_key=api_key)
    return _client


def knowledge_collection_name(*, provider_id: int | None, model_id: str | None) -> str:
    """
    按向量模型隔离 Qdrant 集合，避免维度混用

    :param provider_id: 供应商 ID
    :param model_id: 模型 ID
    :return:
    """
    selected = (model_id or '').strip()
    base = settings.AI_BUDDY_QDRANT_COLLECTION.strip() or 'ai_buddy_knowledge'
    if not selected:
        return f'{base}_unbound'
    slug = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in selected)[:48]
    source = 'onnx' if provider_id is None else str(provider_id)
    digest = sha256(selected.encode()).hexdigest()[:24]
    return f'{base}_{source}_{slug}_{digest}'


def _knowledge_point_id(knowledge_id: int, chunk_index: int) -> str:
    """
    生成知识切片的稳定点 ID

    :param knowledge_id: 知识 ID
    :param chunk_index: 切片序号
    :return:
    """
    return str(uuid.uuid5(_POINT_NS, f'{knowledge_id}:{chunk_index}'))


async def _ensure_collection(vector_size: int | None, *, collection_name: str, hybrid: bool) -> None:
    """
    确保知识集合存在且向量维度匹配

    :param vector_size: 向量维度
    :param collection_name: 集合名称
    :param hybrid: 是否使用带关键词向量的版本集合
    :return:
    """
    client = _get_qdrant_client()
    if await client.collection_exists(collection_name):
        info = await client.get_collection(collection_name)
        vectors = info.config.params.vectors
        size = getattr(vectors, 'size', None)
        current_size = int(size) if isinstance(size, int) else None
        if current_size != vector_size:
            raise ValueError(f'向量维度不匹配，请准备新的部署修订版: {current_size} != {vector_size}')
        if hybrid and 'keywords' not in (info.config.params.sparse_vectors or {}):
            raise ValueError('集合缺少关键词向量配置')
        return
    try:
        await client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE) if vector_size else {},
            sparse_vectors_config={'keywords': SparseVectorParams()} if hybrid else None,
        )
    except (UnexpectedResponse, ValueError) as exc:
        already_exists = (
            exc.status_code in (400, 409) and 'already exists' in exc.content.decode(errors='replace').lower()
            if isinstance(exc, UnexpectedResponse)
            else str(exc) == f'Collection {collection_name} already exists'
        )
        if not already_exists or not await client.collection_exists(collection_name):
            raise
        info = await client.get_collection(collection_name)
        current_size = getattr(info.config.params.vectors, 'size', None)
        if current_size != vector_size:
            raise ValueError(f'Qdrant 集合并发创建时维度不匹配: {current_size} != {vector_size}') from exc
    if _is_memory_qdrant():
        return
    for name in ('knowledge_id', 'base_id') if hybrid else ('knowledge_id',):
        await client.create_payload_index(
            collection_name=collection_name, field_name=name, field_schema=PayloadSchemaType.INTEGER
        )


def _identifiers(text: str) -> set[str]:
    """只匹配完整的字母数字混合编号，避免把错误码前缀当作命中"""
    words = re.findall(r'[a-z0-9]+(?:[._/-][a-z0-9]+)*', unicodedata.normalize('NFKC', text).lower())
    return {word for word in words if any(ch.isalpha() for ch in word) and any(ch.isdigit() for ch in word)}


def keyword_vector(text: str) -> SparseVector:
    """中文相邻字组与完整编号分别编码，避免英文缩写和错误码被拆散"""
    terms = []
    for word in re.findall(r'[一-鿿]+|[a-z0-9]+(?:[._/-][a-z0-9]+)*', unicodedata.normalize('NFKC', text).lower()):
        if '一' <= word[0] <= '鿿' and len(word) > 1:
            terms.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            terms.append(word)
    counts = Counter(crc32(term.encode()) % (2**31) for term in terms)
    return SparseVector(indices=list(counts), values=[2 * n / (1 + n) for n in counts.values()])


async def delete_knowledge_points(*, knowledge_ids: Sequence[int], collection_name: str) -> None:
    """按本批文档 ID 清理一个集合中的切片"""
    if not knowledge_ids:
        return
    client = _get_qdrant_client()
    if await client.collection_exists(collection_name):
        await client.delete(
            collection_name=collection_name,
            points_selector=Filter(must=[FieldCondition(key='knowledge_id', match=MatchAny(any=list(knowledge_ids)))]),
            wait=True,
        )


async def count_index_points(*, base_id: int, collection_name: str) -> int:
    client = _get_qdrant_client()
    if not await client.collection_exists(collection_name):
        return 0
    result = await client.count(
        collection_name=collection_name,
        exact=True,
        count_filter=Filter(must=[FieldCondition(key='base_id', match=MatchValue(value=base_id))]),
    )
    return result.count


async def get_index_coverage(*, collection_name: str, stamps: dict[int, str]) -> dict[int, int]:
    """仅校验一批文档的版本、预期片数和序号完整性"""
    client = _get_qdrant_client()
    if not stamps or not await client.collection_exists(collection_name):
        return {}
    offset = None
    expected: dict[int, int] = {}
    found: dict[int, set[int]] = {}
    invalid: set[int] = set()
    while True:
        rows, offset = await client.scroll(
            collection_name=collection_name,
            scroll_filter=Filter(must=[FieldCondition(key='knowledge_id', match=MatchAny(any=list(stamps)))]),
            offset=offset,
            limit=256,
            with_payload=['knowledge_id', 'stamp', 'chunk_count', 'chunk_index'],
            with_vectors=False,
        )
        for row in rows:
            payload = row.payload or {}
            pk = payload.get('knowledge_id')
            count = payload.get('chunk_count')
            i = payload.get('chunk_index')
            if pk not in stamps:
                continue
            if (
                payload.get('stamp') != stamps[pk]
                or type(count) is not int
                or type(i) is not int
                or not 0 <= i < count
                or count != expected.setdefault(pk, count)
                or row.id != _knowledge_point_id(pk, i)
            ):
                invalid.add(pk)
                continue
            found.setdefault(pk, set()).add(i)
        if offset is None:
            break
    return {pk: len(items) for pk, items in found.items() if pk not in invalid and len(items) == expected[pk]}


async def get_chunk_vectors(
    *, collection_name: str, knowledge_id: int, chunks: Sequence[str]
) -> dict[str, list[float]]:
    """限定同一文档和相同编码器，从已有切片按完整输入复用向量"""
    client = _get_qdrant_client()
    if not await client.collection_exists(collection_name):
        return {}
    wanted = set(chunks)
    result = {}
    offset = None
    while True:
        records, offset = await client.scroll(
            collection_name=collection_name,
            offset=offset,
            limit=64,
            scroll_filter=Filter(must=[FieldCondition(key='knowledge_id', match=MatchValue(value=knowledge_id))]),
            with_payload=['content'],
            with_vectors=True,
        )
        for record in records:
            content = (record.payload or {}).get('content')
            vector = record.vector.get('') if isinstance(record.vector, dict) else record.vector
            if content in wanted and isinstance(vector, list) and vector:
                result[content] = vector
        if offset is None or len(result) == len(wanted):
            return result


async def upsert_knowledge_chunks(
    *,
    knowledge_id: int,
    title: str,
    source: str | None,
    chunks: Sequence[str],
    embeddings: Sequence[Sequence[float]] | None,
    collection_name: str,
    base_id: int,
    stamp: str | None,
) -> None:
    """分批写入版本切片，仅在全部写入成功后清除多余的末尾切片"""
    if not chunks or (embeddings is not None and len(chunks) != len(embeddings)):
        raise ValueError('知识切片为空或与向量数量不一致')
    hybrid = stamp is not None
    if not hybrid and embeddings is None:
        raise ValueError('旧版集合不支持仅关键词写入')
    await _ensure_collection(len(embeddings[0]) if embeddings else None, collection_name=collection_name, hybrid=hybrid)
    client = _get_qdrant_client()
    for batch in batched(enumerate(chunks), 64):
        points = []
        for index, chunk in batch:
            vector = list(embeddings[index]) if embeddings is not None else []
            payload_vectors = {'keywords': keyword_vector(chunk)} if hybrid else {}
            if hybrid and vector:
                payload_vectors[''] = vector
            points.append(
                PointStruct(
                    id=_knowledge_point_id(knowledge_id, index),
                    vector=payload_vectors if hybrid else vector,
                    payload={
                        'knowledge_id': knowledge_id,
                        'base_id': base_id,
                        'stamp': stamp,
                        'chunk_index': index,
                        'chunk_count': len(chunks),
                        'title': title,
                        'source': source,
                        'content': chunk,
                    },
                )
            )
        await client.upsert(collection_name=collection_name, points=points, wait=True)
    await client.delete(
        collection_name=collection_name,
        wait=True,
        points_selector=Filter(
            must=[
                FieldCondition(key='knowledge_id', match=MatchValue(value=knowledge_id)),
                FieldCondition(key='chunk_index', range=Range(gte=len(chunks))),
            ]
        ),
    )


async def search_knowledge_points(
    *,
    query_vector: Sequence[float],
    limit: int,
    collection_name: str,
    ids: Sequence[int],
    keyword: str | None,
    by_document: bool,
    variants: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """在相同可见范围内分别召回，按排名融合后保留原文与位置"""
    if not ids:
        return []
    client = _get_qdrant_client()
    if not await client.collection_exists(collection_name):
        return []
    scope = Filter(
        must=[FieldCondition(key='knowledge_id' if by_document else 'base_id', match=MatchAny(any=list(ids)))]
    )
    queries = []
    if query_vector:
        queries.append((None, list(query_vector)))
    if keyword and (sparse := keyword_vector(keyword)).indices:
        queries.append(('keywords', sparse))
    hits = {}
    queries.extend(('expansion', sparse) for sparse in map(keyword_vector, variants) if sparse.indices)
    for using, query in queries:
        extra = using == 'expansion'
        response = await client.query_points(
            collection_name=collection_name,
            query=query,
            using='keywords' if extra else using,
            query_filter=scope,
            limit=limit,
            with_payload=True,
        )
        for rank, point in enumerate(response.points, start=1):
            if point.score <= 0:
                continue
            hit = hits.setdefault(point.id, {**(point.payload or {}), 'score': 0.0})
            if extra:
                hit['extra'] = max(hit.get('extra', 0.0), 0.5 / (10 + rank))
            else:
                hit['score'] += 1 / (10 + rank)
    return _rank_knowledge_hits(hits, keyword or '', limit)


def _rank_knowledge_hits(hits: dict[Any, dict[str, Any]], keyword: str, limit: int) -> list[dict[str, Any]]:
    """限制多次改写对排名的贡献，明确业务单号必须命中完整编号"""
    codes = evidence_codes(keyword)
    for hit in hits.values():
        hit['score'] = max(hit['score'], hit.pop('extra', 0.0))
    if codes:
        hits = {
            pk: hit
            for pk, hit in hits.items()
            if codes.intersection(evidence_codes(f'{hit.get("title", "")} {hit.get("content", "")}'))
        }
    identifiers = _identifiers(keyword)
    if identifiers:
        for hit in hits.values():
            exact = _identifiers(f'{hit.get("title", "")} {hit.get("content", "")}')
            hit['score'] += len(identifiers & exact) / (10 * len(identifiers))
    return sorted(hits.values(), key=operator.itemgetter('score'), reverse=True)[:limit]


async def clear_index(*, collection_name: str, base_id: int) -> None:
    """只释放指定知识库的版本，保留其他知识库使用的共享集合"""
    client = _get_qdrant_client()
    if await client.collection_exists(collection_name):
        await client.delete(
            collection_name=collection_name,
            wait=True,
            points_selector=Filter(must=[FieldCondition(key='base_id', match=MatchValue(value=base_id))]),
        )


async def adjacent_passages(hits: Sequence[KnowledgeHit]) -> dict[tuple[int, int], str]:
    """仅批量补读已核权命中的相邻片段，逐点核对来源和修订标记"""
    groups = {}
    for hit in hits:
        if not hit.stamp or not hit.collection:
            continue
        expected = groups.setdefault(hit.collection, {})
        for index in (hit.chunk_index - 1, hit.chunk_index + 1):
            if index >= 0:
                expected[_knowledge_point_id(hit.knowledge_id, index)] = (hit.knowledge_id, index, hit.stamp)
    result = {}
    client = _get_qdrant_client()
    for name, expected in groups.items():
        for batch in batched(expected, 128):
            records = await client.retrieve(
                collection_name=name,
                ids=list(batch),
                with_payload=['knowledge_id', 'chunk_index', 'stamp', 'content'],
                with_vectors=False,
            )
            for row in records:
                data = row.payload or {}
                key = (data.get('knowledge_id'), data.get('chunk_index'), data.get('stamp'))
                if expected.get(row.id) == key and data.get('content'):
                    result[key[:2]] = str(data['content'])
    return result
