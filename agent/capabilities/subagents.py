from dataclasses import dataclass, field, replace
from typing import Any, Self

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, Caching
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai_harness.repair_tool_arguments import RepairToolArguments
from pydantic_ai_harness.sub_agents import DynamicAgentSpec, DynamicAgents, SubAgent, SubAgents, TaskControl

from backend.core.conf import settings
from backend.plugin.ai_buddy.agent.capabilities.base import build_instrumentation, function_tools_allowed
from backend.plugin.ai_buddy.agent.capabilities.runtime_hooks import build_tool_policy_hooks
from backend.plugin.ai_buddy.agent.model_settings import build_model_settings
from backend.plugin.ai_buddy.agent.subagent_tools import build_subagent_toolset
from backend.plugin.ai_buddy.crud.crud_subagent import ai_buddy_subagent_dao
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam
from backend.plugin.ai_buddy.utils.run_timeout import resolve_run_timeout


@dataclass(kw_only=True)
class DynamicAgentBudget(AbstractCapability[ChatAgentDeps]):
    """动态代理工厂只返回 Agent，按每次委派独立计量，保留 SDK 对父运行的用量归集"""

    limits: UsageLimits
    usage: RunUsage = field(default_factory=RunUsage, init=False)

    async def for_run(self, ctx: RunContext[ChatAgentDeps]) -> Self:
        """并行或重复委派不能共享本地计数器"""
        return replace(self)

    async def after_model_request(
        self,
        ctx: RunContext[ChatAgentDeps],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        """按整批检查下一步工具调用，超限时告知主代理并保留本次响应的实际用量"""
        self.usage.incr(response.usage)
        self.usage.requests += 1
        self.usage.tool_calls += len(response.tool_calls)
        try:
            self.limits.check_tokens(self.usage)
            if response.tool_calls:
                self.limits.check_before_tool_call(self.usage)
                self.limits.check_before_request(self.usage)
        except UsageLimitExceeded:
            return replace(
                response, parts=[TextPart('子代理已达到本次委派的用量上限，请缩小任务范围')], finish_reason='length'
            )
        return response


async def build_subagents_capability(ctx: CapabilityContext) -> CapabilityResult:
    """
    按子代理目录装配本轮子代理

    :param ctx: 能力构建上下文
    :return:
    """
    if ctx.model is None:
        return CapabilityResult(capability=None)
    if not isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam):
        return CapabilityResult(capability=None)
    if not function_tools_allowed(
        adapter=ctx.adapter,
        supports_tools=ctx.supports_tools,
        has_builtin_tools=ctx.has_builtin_tools,
    ):
        return CapabilityResult(capability=None)

    catalog = []
    if ctx.user_id is not None:
        catalog = list(await ai_buddy_subagent_dao.get_all(ctx.db, ctx.user_id))
    limits = UsageLimits(
        request_limit=settings.AI_BUDDY_AGENT_SUBAGENT_REQUEST_LIMIT,
        tool_calls_limit=settings.AI_BUDDY_AGENT_SUBAGENT_TOOL_CALLS_LIMIT,
        total_tokens_limit=settings.AI_BUDDY_AGENT_SUBAGENT_TOKEN_LIMIT,
    )
    dynamic_agents = _build_dynamic_agents(ctx, limits=limits)
    if not catalog and dynamic_agents is None:
        return CapabilityResult(capability=None)
    agents = [
        SubAgent(
            Agent(
                ctx.model,
                name=item.name,
                deps_type=ChatAgentDeps,
                instructions=item.prompt,
                toolsets=[build_subagent_toolset()],
                model_settings=build_model_settings(adapter=ctx.adapter, forwarded_props=ctx.forwarded_props),
            ),
            description=item.description,
            usage_limits=limits,
            timeout=resolve_run_timeout(ctx.forwarded_props.run_timeout),
        )
        for item in catalog
    ]
    return CapabilityResult(
        capability=SubAgents(
            agents=agents,
            dynamic_agents=dynamic_agents,
            task_control=_build_task_control(ctx),
            shared_capabilities=[
                Caching(ctx.forwarded_props.cache_enabled),
                *([build_instrumentation()] if settings.AI_BUDDY_AGENT_INSTRUMENTATION_ENABLED else []),
                RepairToolArguments(),
                build_tool_policy_hooks(
                    policies=ctx.forwarded_props.tool_policies or {},
                    mcp_approve_writes=ctx.forwarded_props.mcp_approve_writes,
                    allow_ask=False,
                ),
            ],
        ),
        introduces_function_tool_source=True,
    )


def _build_dynamic_agents(ctx: CapabilityContext, *, limits: UsageLimits) -> DynamicAgents[ChatAgentDeps] | None:
    """
    构建运行期动态子代理能力，模型可按需创建临时子代理

    :param ctx: 能力构建上下文
    :param limits: 单次委派的独立预算
    :return:
    """
    if not settings.AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_ENABLED:
        return None

    def build_agent(spec: DynamicAgentSpec) -> Agent[ChatAgentDeps, Any]:
        """
        按模型给出的设定构建临时子代理

        :param spec: 动态子代理设定
        :return:
        """
        return Agent(
            ctx.model,
            # SDK 将模型创建的名称、描述和指令作为委派数据传递
            name='buddy-dynamic',
            deps_type=ChatAgentDeps,
            toolsets=[build_subagent_toolset()],
            model_settings=build_model_settings(adapter=ctx.adapter, forwarded_props=ctx.forwarded_props),
            capabilities=[DynamicAgentBudget(limits=limits)],
        )

    return DynamicAgents(max_agents=settings.AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_MAX, factory=build_agent)


def _build_task_control(ctx: CapabilityContext) -> TaskControl | None:
    """
    构建子任务管控能力，仅在后台子代理所有者已绑定时开启

    :param ctx: 能力构建上下文
    :return:
    """
    if not isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam):
        return None
    if not ctx.forwarded_props.background_subagents_enabled or not ctx.conversation_id:
        return None
    return TaskControl()
