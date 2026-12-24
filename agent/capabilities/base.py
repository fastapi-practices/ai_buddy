from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic_ai import Tool
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.toolsets import FunctionToolset

from backend.core.conf import settings
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.enums import AIBuddyProviderType
from backend.plugin.ai_buddy.provider.base import ProviderAdapter

type CapabilityOutcome = CapabilityResult | Sequence[CapabilityResult]
type CapabilityBuilder = Callable[[CapabilityContext], CapabilityOutcome | Awaitable[CapabilityOutcome]]


def build_instrumentation() -> Instrumentation:
    """复用宿主 OTel 配置，追踪调用耗时与用量，排除对话正文、工具参数和二进制内容"""
    return Instrumentation(settings=InstrumentationSettings(include_content=False, include_binary_content=False))


def build_function_toolset(
    *tools: Tool[Any],
    read_only: Sequence[Callable[..., Any]] = (),
    sequential: Sequence[Callable[..., Any]] = (),
) -> FunctionToolset[ChatAgentDeps]:
    """
    为普通函数工具统一设置执行时限，人工交互由独立工具集管理

    :param tools: SDK 工具
    :param read_only: 可并行的只读函数
    :param sequential: 需要独占执行的函数
    :return:
    """
    toolset = FunctionToolset[ChatAgentDeps](tools, timeout=settings.AI_BUDDY_AGENT_TOOL_TIMEOUT_SECONDS)
    for handler in read_only:
        toolset.add_function(handler, metadata={'read_only': True})
    for handler in sequential:
        toolset.add_function(handler, sequential=True, metadata={'read_only': False})
    return toolset


def function_tools_allowed(
    *,
    adapter: ProviderAdapter,
    supports_tools: bool,
    has_builtin_tools: bool,
) -> bool:
    """
    判断当前组合是否允许函数工具

    Google 不支持 builtin tools 与 function tools 混用

    :param adapter: 供应商适配器
    :param supports_tools: 模型是否支持 function tools
    :param has_builtin_tools: 是否已存在 builtin tools
    :return:
    """
    if not supports_tools:
        return False
    return not (adapter.provider_type == AIBuddyProviderType.google and has_builtin_tools)


def native_builtin_allowed(*, adapter: ProviderAdapter) -> bool:
    """
    判断当前供应商是否允许挂载原生 builtin 工具

    Google 不能把原生工具和工作区函数工具混用，work agent 优先保留函数工具

    :param adapter: 供应商适配器
    :return:
    """
    return adapter.provider_type != AIBuddyProviderType.google
