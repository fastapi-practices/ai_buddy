import asyncio

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from time import monotonic

from pydantic_ai.messages import TextContent
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.plugin.ai_buddy.agent.mcp import BuddyMCPToolset, build_mcp_toolset
from backend.plugin.ai_buddy.schema.mcp import (
    GetAIBuddyMcpCatalogDetail,
    GetAIBuddyMcpEntryDetail,
    GetAIBuddyMcpToolDetail,
    ReadAIBuddyMcpEntryParam,
)
from backend.plugin.ai_buddy.service.mcp_oauth_service import ai_buddy_mcp_oauth_service
from backend.plugin.ai_buddy.service.mcp_service import ai_buddy_mcp_service
from backend.plugin.ai_buddy.service.mcp_usage_service import ai_buddy_mcp_usage_service
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID


class AIBuddyMcpCatalogService:
    """按当前用户连接已保存的 MCP，不接受客户端传入的命令和地址"""

    @staticmethod
    @asynccontextmanager
    async def _session(
        *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool, inspect: bool = False
    ) -> AsyncGenerator[BuddyMCPToolset]:
        """管理员可以检查尚未发布的内置服务，不能借用他人的个人连接"""
        if inspect and is_superuser:
            server = await ai_buddy_mcp_service.get(db=db, pk=pk, user_id=user_id, is_superuser=True)
            if server.user_id not in (SYSTEM_OWNER_USER_ID, user_id):
                raise errors.ForbiddenError(msg='不能查看其他用户的个人连接')
        else:
            (server,) = await ai_buddy_mcp_service.get_by_ids(
                db=db, mcp_ids=[pk], user_id=user_id, is_superuser=is_superuser
            )
        headers = await ai_buddy_mcp_oauth_service.headers_for_servers(db=db, mcps=[server], user_id=user_id)
        try:
            async with asyncio.timeout(min(180, server.timeout + 15)):
                async with build_mcp_toolset(mcp=server, headers=headers[pk]) as session:
                    yield session
        except errors.BaseExceptionError:
            raise
        except TimeoutError as exc:
            raise errors.RequestError(msg='MCP 连接超时，请检查服务状态') from exc
        except Exception as exc:
            raise errors.RequestError(msg='MCP 请求失败，请检查服务和授权配置') from exc

    async def inspect(
        self, *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool
    ) -> GetAIBuddyMcpCatalogDetail:
        """读取服务声明的能力清单，不执行工具或加载资源正文"""
        started = monotonic()
        async with self._session(db=db, pk=pk, user_id=user_id, is_superuser=is_superuser, inspect=True) as session:
            tools = await session.discover_tools() if is_superuser else await session.list_tools()
            prompts = await session.list_prompts()
            resources = await session.list_resources()
        elapsed_ms = round((monotonic() - started) * 1000)
        stats = await ai_buddy_mcp_usage_service.today(mcp_id=pk) if is_superuser else {}
        entries = []
        for tool in tools:
            calls = stats.get(f'calls:{tool.name}', 0)
            annotations = tool.annotations
            entries.append(
                GetAIBuddyMcpToolDetail(
                    name=tool.name,
                    description=tool.description,
                    read_only=bool(annotations and annotations.read_only_hint and not annotations.destructive_hint),
                    policy=session.policy(tool.name),
                    calls=calls if is_superuser else None,
                    errors=stats.get(f'errors:{tool.name}', 0) if is_superuser else None,
                    average_ms=round(stats.get(f'ms:{tool.name}', 0) / calls) if calls else None,
                )
            )
        return GetAIBuddyMcpCatalogDetail(
            elapsed_ms=elapsed_ms,
            tools=entries,
            prompts=[
                GetAIBuddyMcpEntryDetail(
                    name=item.name,
                    description=item.description,
                    arguments={arg.name: bool(arg.required) for arg in item.arguments or []},
                )
                for item in prompts
            ],
            resources=[
                GetAIBuddyMcpEntryDetail(name=item.name, description=item.description, uri=item.uri)
                for item in resources
                if not item.uri.startswith('ui://')
            ],
        )

    async def read(
        self, *, db: AsyncSession, pk: int, user_id: int, is_superuser: bool, obj: ReadAIBuddyMcpEntryParam
    ) -> str:
        """仅预览已声明的文本，提示词与资源内容不自动执行"""
        async with self._session(db=db, pk=pk, user_id=user_id, is_superuser=is_superuser) as session:
            if obj.kind == 'prompt':
                prompts = await session.list_prompts()
                prompt = next((item for item in prompts if item.name == obj.key), None)
                if prompt is None:
                    raise errors.NotFoundError(msg='MCP 提示词不可用')
                args = {arg.name: arg.required for arg in prompt.arguments or []}
                if obj.arguments.keys() - args.keys() or any(
                    required and not obj.arguments.get(key) for key, required in args.items()
                ):
                    raise errors.RequestError(msg='提示词参数与服务声明不符')
                result = await session.get_prompt(obj.key, obj.arguments)
                parts = [
                    item.content.content if isinstance(item.content, TextContent) else None for item in result.messages
                ]
            else:
                resources = await session.list_resources()
                resource = next((item for item in resources if item.uri == obj.key), None)
                if not resource or obj.key.startswith('ui://') or obj.arguments:
                    raise errors.NotFoundError(msg='MCP 资源不可用')
                content = await session.read_resource(resource)
                parts = content if isinstance(content, list) else [content]
            if not parts or not all(isinstance(item, str) for item in parts):
                raise errors.RequestError(msg='仅支持预览文本内容')
            text = '\n\n'.join(parts)
            if len(text.encode()) > 256 * 1024:
                raise errors.RequestError(msg='内容超过 256 KB')
            return text


ai_buddy_mcp_catalog_service = AIBuddyMcpCatalogService()
