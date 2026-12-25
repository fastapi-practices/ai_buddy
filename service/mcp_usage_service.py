import asyncio

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic

from redis.exceptions import RedisError

from backend.common.log import log
from backend.database.redis import redis_client
from backend.utils.timezone import timezone


@dataclass
class McpCallStatus:
    """协议错误和异常都计入失败次数"""

    is_error: bool = False


class AIBuddyMcpUsageService:
    """仅记录每日工具调用次数、失败次数和耗时，不记录输入输出"""

    @staticmethod
    def _key(mcp_id: int) -> str:
        """使用平台时区划分自然日"""
        return f'ai-buddy:mcp:usage:{mcp_id}:{timezone.now():%Y%m%d}'

    @asynccontextmanager
    async def track(self, *, mcp_id: int, name: str) -> AsyncGenerator[McpCallStatus]:
        """统计一次实际调用，统计故障不影响工具结果"""
        started = monotonic()
        status = McpCallStatus()
        failed = True
        try:
            yield status
            failed = status.is_error
        finally:
            key = self._key(mcp_id)
            try:
                async with asyncio.timeout(1), redis_client.pipeline() as pipe:
                    pipe.hincrby(key, f'calls:{name}', 1)
                    pipe.hincrby(key, f'errors:{name}', int(failed))
                    pipe.hincrby(key, f'ms:{name}', round((monotonic() - started) * 1000))
                    pipe.expire(key, 172800)
                    await pipe.execute()
            except (RedisError, TimeoutError):
                log.warning(f'MCP 调用统计写入失败，服务 ID {mcp_id}')

    async def today(self, *, mcp_id: int) -> dict[str, int]:
        """按服务获取今日汇总"""
        try:
            async with asyncio.timeout(1):
                values = await redis_client.hgetall(self._key(mcp_id))
                return {name: int(value) for name, value in values.items()}
        except (RedisError, TimeoutError):
            log.warning(f'MCP 调用统计读取失败，服务 ID {mcp_id}')
            return {}


ai_buddy_mcp_usage_service = AIBuddyMcpUsageService()
