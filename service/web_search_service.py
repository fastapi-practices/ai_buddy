from dataclasses import dataclass, field

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.enums import StatusType
from backend.common.exception import errors
from backend.database.redis import redis_client
from backend.plugin.ai_buddy.schema.web_search import (
    SEARCH_ENDPOINTS,
    AIBuddySearchPolicy,
    AIBuddySearchProvider,
    GetAIBuddySearchUsageDetail,
    GetAIBuddyWebSearchAvailabilityDetail,
    GetAIBuddyWebSearchSettingsDetail,
    UpdateAIBuddyWebSearchParam,
)
from backend.plugin.ai_buddy.utils.dynamic_config import get_ai_buddy_config_snapshot
from backend.plugin.config.enums import ConfigType
from backend.plugin.config.schema.config import UpdateConfigsParam
from backend.plugin.config.service.config_service import config_service
from backend.utils.timezone import timezone

_POLICY_KEY = 'AI_BUDDY_SEARCH_POLICY'
_KEY_NAMES = {name: f'AI_BUDDY_{name.upper()}_API_KEY' for name in SEARCH_ENDPOINTS if name != 'duckduckgo'}


@dataclass(slots=True)
class SearchRuntime:
    """单轮搜索配置，凭据不参与日志和对外响应"""

    active: bool
    policy: AIBuddySearchPolicy
    keys: dict[str, str] = field(repr=False)

    @property
    def automatic(self) -> list[AIBuddySearchProvider]:
        """可用性、后台预览和实际请求共用同一份调度规则"""
        if not self.active or self.policy.strategy == 'builtin':
            return []
        return sorted(
            (
                p
                for p in self.policy.providers
                if p.priority is not None
                and (self.policy.allow_global or p.region == 'cn')
                and (self.keys.get(p.engine) or p.engine in ('keenable', 'duckduckgo'))
            ),
            key=lambda p: p.priority or 0,
        )


def _usage_key() -> str:
    """统计只保留按日聚合的计数，不保存搜索词"""
    return f'fba:ai_buddy:web_search:{timezone.now():%Y%m%d}'


class AIBuddyWebSearchService:
    """搜索设置、可用性与用量"""

    @staticmethod
    async def runtime(*, db: AsyncSession) -> SearchRuntime:
        status, values = await get_ai_buddy_config_snapshot(db)
        try:
            policy = AIBuddySearchPolicy.from_storage(value=values.get(_POLICY_KEY, ''))
        except ValueError as exc:
            raise errors.RequestError(msg='联网搜索策略无效，请检查后台配置') from exc
        return SearchRuntime(
            active=status == StatusType.enable,
            policy=policy,
            keys={engine: values.get(key, '').strip() for engine, key in _KEY_NAMES.items()},
        )

    async def get_availability(self, *, db: AsyncSession) -> GetAIBuddyWebSearchAvailabilityDetail:
        """客户端只需判断能否联网，不返回服务商或凭据状态"""
        runtime = await self.runtime(db=db)
        native = runtime.policy.strategy == 'builtin'
        return GetAIBuddyWebSearchAvailabilityDetail(
            available=runtime.active and (native or bool(runtime.automatic)),
            requires_tools=not native,
        )

    @staticmethod
    async def record_usage(*, provider: AIBuddySearchProvider, outcome: str, elapsed_ms: int) -> None:
        """根据实际请求次数记录用量和估算成本，统计不可用时不阻断搜索"""
        key = _usage_key()
        prefix = provider.engine
        try:
            async with redis_client.pipeline() as pipe:
                pipe.hincrby(key, f'{prefix}:calls', 1)
                pipe.hincrby(key, f'{prefix}:latency', elapsed_ms)
                pipe.hincrby(key, f'{prefix}:micros', round(provider.price_per_thousand * 1000))
                if outcome != 'success':
                    pipe.hincrby(key, f'{prefix}:{outcome}', 1)
                pipe.expire(key, 7 * 86400)
                await pipe.execute()
        except RedisError:
            return

    async def get_settings(self, *, db: AsyncSession) -> GetAIBuddyWebSearchSettingsDetail:
        runtime = await self.runtime(db=db)
        usage = None
        try:
            counters = await redis_client.hgetall(_usage_key())
        except RedisError:
            pass
        else:
            usage = {}
            for engine in SEARCH_ENDPOINTS:
                calls = int(counters.get(f'{engine}:calls', 0))
                usage[engine] = GetAIBuddySearchUsageDetail(
                    calls=calls,
                    failures=int(counters.get(f'{engine}:failures', 0)),
                    empty=int(counters.get(f'{engine}:empty', 0)),
                    latency_ms=round(int(counters.get(f'{engine}:latency', 0)) / max(calls, 1)),
                    estimated_cost=int(counters.get(f'{engine}:micros', 0)) / 1_000_000,
                )
        return GetAIBuddyWebSearchSettingsDetail(
            active=runtime.active,
            policy=runtime.policy,
            endpoints=SEARCH_ENDPOINTS,
            automatic=[p.engine for p in runtime.automatic],
            configured=[name for name, value in runtime.keys.items() if value],
            usage=usage,
        )

    @staticmethod
    async def update_settings(*, db: AsyncSession, obj: UpdateAIBuddyWebSearchParam) -> None:
        """仅修改搜索专属参数，切换接口地址时不转发旧密钥"""
        rows = await config_service.get_all(db=db, type=ConfigType.ai)
        records = {row.key: row for row in rows if row is not None}
        if _POLICY_KEY not in records or not set(_KEY_NAMES.values()) <= records.keys():
            raise errors.RequestError(msg='缺少搜索参数，请先执行联网搜索增量脚本')
        previous = AIBuddySearchPolicy.from_storage(value=records[_POLICY_KEY].value or '{}')
        endpoints = {p.engine: p.endpoint for p in previous.providers}
        values = {_POLICY_KEY: obj.policy.model_dump_json()}
        for provider in obj.policy.providers:
            engine = provider.engine
            if engine not in _KEY_NAMES:
                continue
            key = _KEY_NAMES[engine]
            if engine in obj.credentials:
                value = obj.credentials[engine].get_secret_value().strip()
                if len(value) > 4096 or (value and not value.isprintable()):
                    raise errors.RequestError(msg='搜索密钥格式不正确')
                values[key] = value
            elif endpoints[engine] != provider.endpoint and records[key].value:
                raise errors.RequestError(msg='更换搜索接口地址时请重新输入密钥或清除旧密钥')
        changes = [
            UpdateConfigsParam.model_validate(records[key], from_attributes=True).model_copy(
                update={'value': value, 'is_frontend': False}
            )
            for key, value in values.items()
        ]
        await config_service.bulk_update(db=db, objs=changes)


ai_buddy_web_search_service = AIBuddyWebSearchService()
