from collections.abc import Sequence
from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities import Hooks
from pydantic_ai.messages import ModelResponse, TextPart, ThinkingPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai_harness.guardrails import (
    GuardrailResult,
    InputGuardrail,
    OutputGuardrail,
    StreamGuardrail,
    StreamGuardrailPart,
    ToolGuardrail,
)
from pydantic_ai_harness.guardrails.detectors import for_text, for_tool_result_text, redact_secrets

from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.enums import AIBuddyChatGenerationType
from backend.plugin.ai_buddy.security.output_redaction import redact_model_response, redact_output_text
from backend.plugin.ai_buddy.security.pii import compose_text_guard, redact_pii


def redact_response_history(
    ctx: RunContext[ChatAgentDeps], *, request_context: ModelRequestContext, response: ModelResponse
) -> ModelResponse:
    """
    在响应写入历史前清洗文本

    :param ctx: 运行上下文
    :param request_context: 请求上下文
    :param response: 模型响应
    :return:
    """
    del ctx, request_context
    return redact_model_response(response)


def redact_stream_part(part: StreamGuardrailPart) -> GuardrailResult:
    """
    清洗 SDK 收集齐的文本或思考分段

    :param part: 发送给客户端的完整分段
    :return:
    """
    if isinstance(part, TextPart | ThinkingPart):
        content = redact_output_text(part.content)
        if content != part.content:
            return GuardrailResult.replace(replace(part, content=content))
    return GuardrailResult.allow()


def build_guardrail_capabilities(ctx: CapabilityContext) -> Sequence[CapabilityResult]:
    """
    清洗输入、模型输出和工具结果中的敏感数据

    :param ctx: 能力构建上下文
    :return:
    """
    if ctx.forwarded_props.generation_type != AIBuddyChatGenerationType.text:
        return ()
    guard = compose_text_guard(redact_secrets, redact_pii)
    return (
        CapabilityResult(capability=InputGuardrail(guard=guard)),
        CapabilityResult(capability=Hooks(id='redact-model-history', after_model_request=redact_response_history)),
        CapabilityResult(capability=StreamGuardrail(guard=redact_stream_part)),
        CapabilityResult(capability=OutputGuardrail(guard=for_text(guard, on_other='allow'))),
        CapabilityResult(capability=ToolGuardrail(result_guard=for_tool_result_text(guard, on_other='allow'))),
    )
