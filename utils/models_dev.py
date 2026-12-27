import asyncio
import json

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from redis.exceptions import LockError
from starlette.concurrency import run_in_threadpool

from backend.common.exception import errors
from backend.database.redis import redis_client
from backend.plugin.ai_buddy.enums import AIBuddyProviderType

MODELS_DEV_API_URL = 'https://models.dev/api.json?type=all'
MODELS_DEV_TIMEOUT_SECONDS = 30
MODELS_DEV_CACHE_SECONDS = 3600
CATALOG_KEY = 'fba:ai_buddy:models_dev'

PROVIDER_IDS: dict[AIBuddyProviderType, str] = {
    AIBuddyProviderType.openai: 'openai',
    AIBuddyProviderType.anthropic: 'anthropic',
    AIBuddyProviderType.google: 'google',
    AIBuddyProviderType.xai: 'xai',
    AIBuddyProviderType.openrouter: 'openrouter',
    AIBuddyProviderType.openai_responses: 'openai',
}

SOURCE_PROVIDERS: tuple[str, ...] = ('openrouter', 'opencode-go', 'opencode')


def _api_host(api: object) -> str | None:
    """只用目录中的 HTTPS 地址辨识兼容供应商，不访问这些地址"""
    if not isinstance(api, str) or not api.startswith('https://'):
        return None
    try:
        return urlsplit(api).netloc.lower()
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class CatalogModel:
    """models.dev 中的单个模型"""

    source: str
    model_id: str
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Catalog:
    """models.dev 模型目录"""

    version: str
    exact: dict[tuple[str, str], CatalogModel]
    folded: dict[tuple[str, str], CatalogModel]
    aliases: dict[str, dict[tuple[str, str], CatalogModel]]
    hosts: dict[str, set[str]] = field(default_factory=dict)
    versions: dict[str, dict[str, CatalogModel]] = field(default_factory=dict)

    @classmethod
    def from_json(cls, version: str, payload: bytes | str) -> 'Catalog':
        """在工作线程中解析目录，只为可用来源构建一次索引"""
        providers = json.loads(payload)
        if not isinstance(providers, dict):
            raise TypeError('模型目录格式错误')
        catalog = cls(version=version, exact={}, folded={}, aliases={})
        for source, provider in providers.items():
            models = provider.get('models') if isinstance(provider, dict) else None
            if not isinstance(models, dict):
                continue
            if host := _api_host(provider.get('api')):
                catalog.hosts.setdefault(host, set()).add(source)
            for key, data in models.items():
                if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id']:
                    continue
                catalog._index_model(CatalogModel(source=source, model_id=key, data=data))
        if not catalog.exact:
            raise ValueError('模型目录没有可用的模型')
        return catalog

    def _index_model(self, entry: CatalogModel) -> None:
        """保留每个渠道的别名报价，同时按标准型号归并能力候选"""
        source, key = entry.source, entry.model_id
        self.exact[source, key] = entry
        self.folded.setdefault((source, key.lower()), entry)
        canonical = entry.data.get('canonical_model_id')
        if isinstance(canonical, str) and '/' in canonical:
            versions = self.versions.setdefault(key.rsplit('/', 1)[-1].lower(), {})
            previous = versions.get(canonical.lower())
            if previous is None or (source, key) < (previous.source, previous.model_id):
                versions[canonical.lower()] = entry
        for alias in (key, entry.data['id'], canonical):
            if isinstance(alias, str) and alias:
                self.aliases.setdefault(alias.rsplit('/', 1)[-1].lower(), {})[source, key] = entry

    def capability_candidates(self, *, source: str, model_id: str) -> list[CatalogModel]:
        """同一标准型号只显示一次，保留不同版本，优先使用原厂和聚合目录的标准记录"""
        name = model_id.lower()
        direct = [
            entry for key in dict.fromkeys((source, *SOURCE_PROVIDERS)) if (entry := self.folded.get((key, name)))
        ]
        versions = self.versions.get(name)
        if not versions or (len(versions) == 1 and len(direct) == 1):
            return direct
        entries = [entry for entry in direct if not entry.data.get('canonical_model_id')]
        for canonical, fallback in sorted(versions.items()):
            owner, _, identifier = canonical.partition('/')
            if not owner or not identifier:
                continue
            for origin in (owner, *SOURCE_PROVIDERS):
                entry = self.folded.get((origin, identifier if origin == owner else canonical))
                declared = entry.data.get('canonical_model_id') if entry else None
                if entry and isinstance(declared, str) and declared.lower() == canonical:
                    entries.append(entry)
                    break
            else:
                entries.append(fallback)
        return entries

    def match(
        self, *, provider_type: int, api_host: str, model_id: str, distinct_sources: bool = False
    ) -> tuple[list[CatalogModel], bool]:
        """按实际地址和型号匹配，仅信任官方 HTTPS 地址下的完整 ID，报价需区分渠道"""
        kind = AIBuddyProviderType(provider_type)
        source = PROVIDER_IDS[kind]
        host = urlsplit(api_host.strip())
        domain = host.netloc.lower()
        official = host.scheme == 'https' and domain == urlsplit(kind.default_api_host).netloc
        if official and (entry := self.exact.get((source, model_id))):
            return [entry], entry.data.get('id') == model_id
        origins = sorted(self.hosts.get(domain, ())) if not official else []
        matches = [self.exact[key, model_id] for key in origins if (key, model_id) in self.exact]
        if matches:
            return matches, False
        prefix, sep, identifier = model_id.partition('/')
        if sep and (entry := self.exact.get((prefix, identifier))):
            return [entry], False

        entries = self.capability_candidates(source=source, model_id=model_id)
        if not distinct_sources:
            return entries, False
        # 同一标准型号经不同渠道调用时可能有不同价格，不能按标准 ID 合并
        name = model_id.rsplit('/', 1)[-1].lower()
        aliases = self.aliases.get(name, {})
        preferred = dict.fromkeys((*origins, source, *SOURCE_PROVIDERS))
        options = {
            key: item
            for key, item in aliases.items()
            if key[0] in preferred or key[0] == prefix or item.data.get('canonical_model_id') == f'{key[0]}/{key[1]}'
        }
        for item in entries:
            options[item.source, item.model_id] = item
        return sorted(
            options.values(), key=lambda item: (item.source not in origins, item.source, item.model_id)
        ), False


_catalog: Catalog | None = None
_catalog_lock = asyncio.Lock()


async def get_catalog() -> Catalog:
    """复用进程内索引，Redis 目录过期时只允许一个进程下载"""
    global _catalog
    async with _catalog_lock:
        version = await redis_client.hget(CATALOG_KEY, 'version')
        if _catalog and _catalog.version == version:
            return _catalog
        try:
            if not version:
                async with redis_client.lock(f'{CATALOG_KEY}:lock', timeout=50, blocking_timeout=40):
                    if not await redis_client.hexists(CATALOG_KEY, 'version'):
                        async with asyncio.timeout(35), httpx.AsyncClient(timeout=MODELS_DEV_TIMEOUT_SECONDS) as client:
                            response = await client.get(MODELS_DEV_API_URL)
                            response.raise_for_status()
                        version = datetime.now(UTC).isoformat()
                        catalog = await run_in_threadpool(Catalog.from_json, version, response.content)
                        async with redis_client.pipeline() as pipe:
                            pipe.hset(CATALOG_KEY, mapping={'version': version, 'payload': response.content})
                            pipe.expire(CATALOG_KEY, MODELS_DEV_CACHE_SECONDS)
                            await pipe.execute()
                        _catalog = catalog
                        return catalog
            version, payload = await redis_client.hmget(CATALOG_KEY, 'version', 'payload')
            if not isinstance(version, str) or not payload:
                raise errors.RequestError(msg='模型目录已过期，请重新预览')
            _catalog = await run_in_threadpool(Catalog.from_json, version, payload)
        except (httpx.HTTPError, ValueError, TypeError, TimeoutError, LockError) as exc:
            raise errors.RequestError(msg='获取 models.dev 模型数据失败，请稍后重试') from exc
        return _catalog
