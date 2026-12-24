from pydantic_ai.native_tools import AdvisorTool
from pydantic_ai_harness.advisor import Advisor
from pydantic_ai_harness.trajectory_judge import TrajectoryJudge

from backend.common.exception import errors
from backend.plugin.ai_buddy.agent.capabilities.base import function_tools_allowed, native_builtin_allowed
from backend.plugin.ai_buddy.agent.models import auxiliary_model_name, bind_auxiliary_model, validate_auxiliary_model
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam


async def build_advisor_capability(ctx: CapabilityContext) -> list[CapabilityResult]:
    """
    构建顾问能力，并使用主模型进行运行中纠偏

    :param ctx: 能力构建上下文
    :return:
    """
    if not isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam):
        return []
    advisor_model = (ctx.forwarded_props.advisor_model or '').strip()
    if not advisor_model:
        return []

    advisor_name = auxiliary_model_name(ctx, advisor_model)
    if (
        ctx.model is not None
        and native_builtin_allowed(adapter=ctx.adapter)
        and AdvisorTool in ctx.supported_native_tools
        and ctx.model.system in {'anthropic', 'openrouter'}
    ):
        await validate_auxiliary_model(ctx, advisor_name)
        result = CapabilityResult(
            capability=Advisor(f'{ctx.model.system}:{advisor_name}', local=False),
            introduces_builtin_tool=True,
        )
    else:
        if not function_tools_allowed(
            adapter=ctx.adapter, supports_tools=ctx.supports_tools, has_builtin_tools=ctx.has_builtin_tools
        ):
            raise errors.RequestError(msg='当前模型不支持顾问工具，请更换模型或关闭顾问')
        bound_model = await bind_auxiliary_model(ctx, advisor_name)
        result = CapabilityResult(
            capability=Advisor(bound_model, native=False, forward_history=True),
            introduces_function_tool_source=True,
        )

    results = [result]
    if ctx.model is not None:
        results.append(CapabilityResult(capability=TrajectoryJudge(model=ctx.model)))
    return results
