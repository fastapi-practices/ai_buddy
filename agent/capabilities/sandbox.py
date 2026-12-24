from collections.abc import Sequence

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai_harness import CodeMode

from backend.plugin.ai_buddy.agent.capabilities.base import function_tools_allowed
from backend.plugin.ai_buddy.agent.capabilities.runtime_hooks import resolve_work_tool_policy
from backend.plugin.ai_buddy.agent.tool_policy import is_mcp_tool
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.enums import AIBuddyToolPolicy
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam

_CODE_MODE_TOOLS: tuple[str, ...] = (
    'search_knowledge',
    'get_knowledge',
    'read_skill_file',
    'list_artifacts',
    'get_artifact',
    'write_artifact',
    'get_current_time',
    'search_conversation_history',
)


def build_sandbox_capabilities(ctx: CapabilityContext) -> Sequence[CapabilityResult]:
    """
    构建本地工作沙箱，不使用模型供应商托管沙箱

    :param ctx: 能力构建上下文
    :return:
    """
    if not isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam):
        return ()
    if not function_tools_allowed(
        adapter=ctx.adapter,
        supports_tools=ctx.supports_tools,
        has_builtin_tools=ctx.has_builtin_tools,
    ):
        return ()
    policies = dict(ctx.forwarded_props.tool_policies or {})
    mcp_approve_writes = ctx.forwarded_props.mcp_approve_writes

    def sandbox_tool(run_ctx: RunContext[ChatAgentDeps], tool_def: ToolDefinition) -> bool:
        """
        判断工具是否属于当前沙箱能力

        :param run_ctx: 运行上下文
        :param tool_def: 工具定义
        :return:
        """
        del run_ctx
        if tool_def.name not in _CODE_MODE_TOOLS or tool_def.kind != 'function' or is_mcp_tool(tool_def):
            return False
        policy = resolve_work_tool_policy(tool_def=tool_def, policies=policies, mcp_approve_writes=mcp_approve_writes)
        return policy == AIBuddyToolPolicy.allow

    return (
        CapabilityResult(
            capability=CodeMode(
                tools=sandbox_tool,
                eager=False,
                speculate='declared',
            ),
            introduces_function_tool_source=True,
        ),
    )
