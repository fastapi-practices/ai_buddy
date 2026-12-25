from functools import partial
from typing import Any

from fastmcp import Client
from mcp.types import Tool
from pydantic_ai import RunContext
from pydantic_ai.mcp import MCPToolset, SSETransport, StreamableHttpTransport
from pydantic_ai.messages import ToolReturn
from pydantic_ai.toolsets.abstract import ToolsetTool

from backend.common.exception import errors
from backend.core.conf import settings
from backend.plugin.ai_buddy.enums import AIBuddyMcpType
from backend.plugin.ai_buddy.model.mcp import AIBuddyMcp
from backend.plugin.ai_buddy.security.ssrf import create_public_http_client
from backend.plugin.ai_buddy.service.mcp_usage_service import ai_buddy_mcp_usage_service
from backend.plugin.ai_buddy.utils.mcp_app import UiExtension
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID


class BuddyMCPToolset(MCPToolset):
    """在原生 MCP Apps 结果中附加宿主校验的服务来源"""

    mcp_id: int
    policies: dict[str, str]

    def policy(self, name: str) -> str:
        """以未添加前缀的原始工具名匹配服务策略"""
        return self.policies.get(name, self.policies.get('*', 'allow'))

    async def discover_tools(self) -> list[Tool]:
        """管理端发现工具时保留停用项"""
        return await super().list_tools() if self.capabilities.tools else []

    async def list_tools(self) -> list[Tool]:
        """对模型和应用同时隐藏被禁用的工具"""
        return [tool for tool in await self.discover_tools() if self.policy(tool.name) != 'deny']

    async def get_tools(self, ctx: RunContext[Any]) -> dict[str, ToolsetTool[Any]]:
        """在工具加前缀前标注服务端强制审批策略"""
        tools = await super().get_tools(ctx)
        for name, tool in tools.items():
            metadata = dict(tool.tool_def.metadata or {})
            metadata['ai_buddy_mcp_policy'] = self.policy(name)
            tool.tool_def.metadata = metadata
        return tools

    async def call_tool_for_app(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """应用调用通过会话和审批校验后再计入统计"""
        if self.policy(name) == 'deny':
            raise errors.ForbiddenError(msg='此 MCP 工具已停用')
        async with ai_buddy_mcp_usage_service.track(mcp_id=self.mcp_id, name=name) as status:
            result = await super().call_tool_for_app(name, arguments)
            status.is_error = bool(result.get('isError'))
            return result

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[Any], tool: ToolsetTool[Any]
    ) -> Any:
        """
        保留 SDK 多模态结果与应用元数据

        :param name: 工具名称
        :param tool_args: 工具参数
        :param ctx: 运行上下文
        :param tool: 工具定义
        :return:
        """
        policy = self.policy(name)
        if policy == 'deny' or (policy == 'ask' and not ctx.tool_call_approved):
            raise errors.ForbiddenError(msg='此 MCP 工具未获准执行')
        async with ai_buddy_mcp_usage_service.track(mcp_id=self.mcp_id, name=name):
            result = await super().call_tool(name, tool_args, ctx, tool)
        if isinstance(result, ToolReturn) and isinstance(result.metadata, dict):
            app = result.metadata.get('mcp_app')
            if isinstance(app, dict) and self.id is not None:
                metadata = dict(app['result'].get('_meta') or {})
                metadata.pop('ui', None)
                metadata['fba/source'] = {
                    'mcpId': str(self.mcp_id) if self.mcp_id >= 2**53 else self.mcp_id,
                    'toolName': name,
                }
                app['result']['_meta'] = metadata
        return result


def build_mcp_toolset(*, mcp: AIBuddyMcp, headers: dict[str, str]) -> BuddyMCPToolset:
    """
    复用工作与应用请求的 MCP 连接配置

    :param mcp: MCP 服务配置
    :param headers: 本轮已校验的用户请求头
    :return:
    """
    endpoint = mcp.url if mcp.user_id == SYSTEM_OWNER_USER_ID else None
    client_factory = partial(create_public_http_client, mcp_endpoint=endpoint)
    if mcp.type not in (AIBuddyMcpType.sse, AIBuddyMcpType.streamable_http):
        raise errors.RequestError(msg='STDIO MCP 仅支持在桌面客户端运行')
    if mcp.type == AIBuddyMcpType.sse:
        if not mcp.url:
            raise errors.RequestError(msg=f'MCP 缺少 SSE URL: {mcp.name}')
        transport = SSETransport(
            url=mcp.url,
            headers=headers,
            sse_read_timeout=mcp.read_timeout,
            httpx_client_factory=client_factory,
        )
    else:
        if not mcp.url:
            raise errors.RequestError(msg=f'MCP 缺少 Streamable HTTP URL: {mcp.name}')
        transport = StreamableHttpTransport(
            url=mcp.url,
            headers=headers,
            httpx_client_factory=client_factory,
        )
    toolset = BuddyMCPToolset(
        Client(
            transport,
            init_timeout=mcp.timeout,
            timeout=min(mcp.read_timeout, settings.AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS),
            extensions=[UiExtension()],
        ),
        id=f'mcp_{mcp.id}',
        max_retries=settings.AI_BUDDY_MCP_MAX_RETRIES,
        include_instructions=mcp.include_instructions,
    )
    toolset.mcp_id = mcp.id
    toolset.policies = dict(mcp.tool_policies or {})
    return toolset
