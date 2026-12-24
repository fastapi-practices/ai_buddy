from collections.abc import Sequence

from exa_py import AsyncExa
from pydantic_ai.capabilities import Toolset, WebFetch, WebSearch, XSearch
from pydantic_ai.common_tools.duckduckgo import duckduckgo_search_tool
from pydantic_ai.common_tools.tavily import tavily_search_tool
from pydantic_ai.native_tools import WebFetchTool, WebSearchTool, XSearchTool
from pydantic_ai_harness import KeenableSearch
from pydantic_ai_harness.exa import ExaSearch
from pydantic_ai_harness.keenable import HttpKeenableClient

from backend.common.exception import errors
from backend.core.conf import settings
from backend.plugin.ai_buddy.agent.capabilities.base import (
    build_function_toolset,
    function_tools_allowed,
    native_builtin_allowed,
)
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult
from backend.plugin.ai_buddy.enums import AIBuddyWebSearchType
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam


def build_search_capabilities(ctx: CapabilityContext) -> Sequence[CapabilityResult]:  # ruff: ignore[complex-structure]
    """
    构建联网搜索能力

    :param ctx: 能力构建上下文
    :return:
    """
    forwarded_props = ctx.forwarded_props
    if not isinstance(forwarded_props, AIBuddyChatForwardedPropsParam):
        return ()
    web_search = forwarded_props.web_search
    allow_functions = function_tools_allowed(
        adapter=ctx.adapter, supports_tools=ctx.supports_tools, has_builtin_tools=ctx.has_builtin_tools
    )
    if web_search not in (AIBuddyWebSearchType.off, AIBuddyWebSearchType.builtin) and not allow_functions:
        raise errors.RequestError(msg='当前模型不支持联网搜索，请更换模型或关闭联网搜索')

    results: list[CapabilityResult] = []
    match web_search:
        case AIBuddyWebSearchType.off:
            pass
        case AIBuddyWebSearchType.builtin:
            # Google 工作模式保留函数工具，使用内置搜索能力的本地后备实现
            use_native = (
                native_builtin_allowed(adapter=ctx.adapter) or not ctx.supports_tools
            ) and WebSearchTool in ctx.supported_native_tools
            if not use_native and not allow_functions:
                raise errors.RequestError(msg='当前模型不支持联网搜索，请更换模型或关闭联网搜索')
            local = False
            if not use_native:
                local = duckduckgo_search_tool()
                local.timeout = settings.AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS
            results.append(
                CapabilityResult(
                    capability=WebSearch(native=use_native, local=local),
                    introduces_builtin_tool=use_native,
                    introduces_function_tool_source=not use_native,
                )
            )
        case AIBuddyWebSearchType.exa:
            if not settings.AI_BUDDY_EXA_API_KEY:
                raise errors.RequestError(msg='未配置 AI_BUDDY_EXA_API_KEY，无法启用 Exa 搜索')
            client = AsyncExa(
                api_key=settings.AI_BUDDY_EXA_API_KEY, timeout=settings.AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS
            )
            ctx.exit_stack.push_async_callback(client.aclose)
            results.append(
                CapabilityResult(
                    capability=ExaSearch(client=client),
                    introduces_function_tool_source=True,
                )
            )
        case AIBuddyWebSearchType.tavily:
            if not settings.AI_BUDDY_TAVILY_API_KEY:
                raise errors.RequestError(msg='未配置 AI_BUDDY_TAVILY_API_KEY，无法启用 Tavily 搜索')
            results.append(
                CapabilityResult(
                    capability=Toolset(
                        build_function_toolset(tavily_search_tool(api_key=settings.AI_BUDDY_TAVILY_API_KEY))
                    ),
                    introduces_function_tool_source=True,
                )
            )
        case AIBuddyWebSearchType.duckduckgo:
            results.append(
                CapabilityResult(
                    capability=Toolset(build_function_toolset(duckduckgo_search_tool())),
                    introduces_function_tool_source=True,
                )
            )
        case AIBuddyWebSearchType.keenable:
            # Keenable 默认免密钥，用托管密钥只是提高限流，缺少密钥时仍然可用
            results.append(
                CapabilityResult(
                    capability=KeenableSearch(
                        client=HttpKeenableClient(api_key=settings.AI_BUDDY_KEENABLE_API_KEY or None),
                    ),
                    introduces_function_tool_source=True,
                )
            )
        case _:
            raise errors.RequestError(msg='不支持的网络搜索模式')

    native_fetch = native_builtin_allowed(adapter=ctx.adapter) and WebFetchTool in ctx.supported_native_tools
    if native_fetch or allow_functions:
        results.append(
            CapabilityResult(
                capability=WebFetch() if native_fetch else WebFetch(native=False, local=True),
                introduces_builtin_tool=native_fetch,
                introduces_function_tool_source=not native_fetch,
            )
        )
    if native_builtin_allowed(adapter=ctx.adapter) and XSearchTool in ctx.supported_native_tools:
        results.append(CapabilityResult(capability=XSearch(), introduces_builtin_tool=True))
    return tuple(results)
