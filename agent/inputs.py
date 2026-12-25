import json
import re

from collections.abc import Sequence
from typing import Any, Literal

from ag_ui.core import Message, RunAgentInput, Tool, ToolMessage, UserMessage
from pydantic import TypeAdapter
from pydantic_ai import (
    AgentRunResult,
    DeferredToolRequests,
    DeferredToolResults,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RunContext,
    ToolCallPart,
    ToolFailed,
    ToolReturn,
    ToolReturnPart,
)
from pydantic_ai import Tool as AgentTool
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.ui.ag_ui import AGUIAdapter

from backend.common.exception import errors
from backend.database.db import uuid4_str
from backend.plugin.ai_buddy.agent.input_requests import wait_for_input
from backend.plugin.ai_buddy.agent.types import ChatAgent
from backend.plugin.ai_buddy.dataclasses import ChatAgentDeps, ChatRunContext
from backend.plugin.ai_buddy.schema.chat import AIBuddyForwardedPropsParam, parse_forwarded_props

_DEFERRED_REQUESTS_KEY = 'buddy_deferred_tool_requests'
_DEFERRED_REQUESTS_ADAPTER = TypeAdapter(DeferredToolRequests)


def build_run_context(
    *,
    run_input: RunAgentInput,
    forwarded_props: AIBuddyForwardedPropsParam | None = None,
    default_conversation_id: str | None = None,
    expected_conversation_id: str | None = None,
) -> ChatRunContext:
    """
    补全 AG-UI 运行参数并保留当前轮用户输入

    :param run_input: 原生 AG-UI 运行参数
    :param forwarded_props: 已校验的聊天扩展参数
    :param default_conversation_id: 默认对话 ID
    :param expected_conversation_id: 路径中的对话 ID
    :return:
    """
    conversation_id = run_input.thread_id or default_conversation_id or uuid4_str()
    if expected_conversation_id is not None and conversation_id != expected_conversation_id:
        raise errors.RequestError(msg='请求体中的对话 ID 与路径不一致')
    resolved_props = parse_forwarded_props(
        forwarded_props.model_copy(deep=True) if forwarded_props is not None else run_input.forwarded_props
    )
    tool_messages: list[ToolMessage] = []
    for message in reversed(run_input.messages):
        if not isinstance(message, ToolMessage):
            break
        tool_messages.append(message)
    tool_messages.reverse()
    current_message = next(
        (message for message in reversed(run_input.messages) if isinstance(message, UserMessage)), None
    )
    current_messages = tool_messages or (
        [current_message] if current_message is not None and not run_input.resume else []
    )
    resolved_input = RunAgentInput.model_validate(
        {
            **run_input.model_dump(mode='python'),
            'thread_id': conversation_id,
            'run_id': run_input.run_id or uuid4_str(),
            'messages': [message.model_dump(mode='python') for message in current_messages],
            'forwarded_props': resolved_props.model_dump(mode='json'),
        },
    )
    return ChatRunContext(
        conversation_id=conversation_id,
        forwarded_props=resolved_props,
        run_input=resolved_input,
    )


def decode_input_messages(*, messages: Sequence[Message]) -> list[ModelMessage]:
    """
    通过官方 AG-UI 转换器解析用户输入

    :param messages: 原生 AG-UI 消息列表
    :return:
    """
    user_messages = [message for message in messages if isinstance(message, UserMessage)]
    return AGUIAdapter.load_messages(user_messages, preserve_file_data=True)


def sanitize_input_messages(
    *,
    agent: ChatAgent,
    run_input: RunAgentInput,
    messages: Sequence[ModelMessage],
) -> list[ModelMessage]:
    """
    按官方 AG-UI 文件规则清洗本轮模型消息

    :param agent: 聊天代理
    :param run_input: 原生 AG-UI 运行参数
    :param messages: 模型消息列表
    :return:
    """
    adapter = AGUIAdapter(
        agent=agent,
        run_input=run_input,
        allow_uploaded_files=True,
        preserve_file_data=True,
    )
    return adapter.sanitize_messages(messages)


def record_deferred_tool_requests(*, result: AgentRunResult[Any], tools: Sequence[Tool]) -> None:
    """
    在服务端消息中保存 SDK 待处理调用的类型和前端可执行的调用

    :param result: 原生代理运行结果
    :param tools: 本轮 AG-UI 前端工具定义
    :return:
    """
    requests = result.output
    if not isinstance(requests, DeferredToolRequests):
        return
    responses = [message for message in result.new_messages() if isinstance(message, ModelResponse)]
    if not responses:
        return

    # 工具实参继续由原始模型消息持有，这里只保存恢复校验需要的状态
    last_response = responses[-1]
    last_response.metadata = {
        **(last_response.metadata or {}),
        _DEFERRED_REQUESTS_KEY: _DEFERRED_REQUESTS_ADAPTER.dump_python(
            requests,
            mode='json',
            exclude={
                'metadata': True,
                'validated_args': True,
                'calls': {'__all__': {'args'}},
                'approvals': {'__all__': {'args'}},
            },
        ),
    }
    tool_names = {tool.name for tool in tools}
    pending_calls = {call.tool_call_id: call.tool_name for call in requests.calls if call.tool_name in tool_names}
    if not pending_calls:
        return
    for message in responses:
        message_calls = {
            part.tool_call_id: part.tool_name
            for part in message.parts
            if isinstance(part, ToolCallPart) and pending_calls.get(part.tool_call_id) == part.tool_name
        }
        if message_calls:
            message.metadata = {**(message.metadata or {}), 'ag_ui_frontend_tool_calls': message_calls}


async def call_local_mcp(ctx: RunContext[ChatAgentDeps], /, **arguments: Any) -> str:
    """仅请求本轮已声明的桌面工具，由客户端确认并返回结果"""
    deps = ctx.deps
    if not ctx.tool_name or not deps.conversation_id or not deps.publish_user_input:
        return '本机 MCP 不可用'
    payload = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
    if len(payload) > 64000:
        return '本机 MCP 调用参数过长'
    response = await wait_for_input(
        conversation_id=deps.conversation_id,
        emit=deps.publish_user_input,
        title='本机 MCP',
        questions=[],
        tool_call_id=ctx.tool_call_id,
        local_mcp=(ctx.tool_name, payload),
    )
    return response['output'] if isinstance(response, dict) else '用户已取消本机 MCP 调用'


def split_frontend_tools(
    tools: Sequence[Tool],
) -> tuple[list[Tool], Literal['sh', 'powershell'] | None, FunctionToolset[ChatAgentDeps] | None]:
    """
    分离本机 MCP 与沙箱声明，其他前端工具仍交由 AG-UI 适配器处理

    :param tools: AG-UI 客户端声明的工具
    :return:
    """
    frontend_tools = []
    shell = None
    local: dict[str, AgentTool[ChatAgentDeps]] = {}
    for tool in tools:
        if tool.name.startswith('local_mcp_'):
            if (
                not re.fullmatch(r'local_mcp_[0-9a-f]{24}_[A-Za-z0-9_-]{1,29}', tool.name)
                or tool.name in local
                or len(local) >= 128
                or len(tool.description or '') > 4096
                or not isinstance(tool.parameters, dict)
                or tool.parameters.get('type') != 'object'
                or len(json.dumps(tool.parameters, ensure_ascii=False)) > 64000
            ):
                raise errors.RequestError(msg='本机 MCP 工具声明无效')
            local[tool.name] = AgentTool.from_schema(
                function=call_local_mcp,
                name=tool.name,
                description=tool.description,
                json_schema=tool.parameters,
                takes_ctx=True,
                sequential=True,
            )
            continue
        if tool.name != 'local_shell':
            frontend_tools.append(tool)
            continue
        syntax = (tool.metadata or {}).get('shell')
        if syntax in ('sh', 'powershell'):
            shell = syntax
    return frontend_tools, shell, FunctionToolset(list(local.values())) if local else None


def build_frontend_tool_results(
    *,
    run_input: RunAgentInput,
    message_history: Sequence[ModelMessage],
) -> DeferredToolResults | None:
    """
    按服务端待执行调用校验并解析原生 AG-UI 前端工具结果

    :param run_input: 原生 AG-UI 运行参数
    :param message_history: 服务端模型消息历史
    :return:
    """
    tool_messages = [message for message in run_input.messages if isinstance(message, ToolMessage)]
    if not tool_messages:
        return None
    response_index = next(
        (
            index
            for index in range(len(message_history) - 1, -1, -1)
            if isinstance(message_history[index], ModelResponse)
        ),
        None,
    )
    if response_index is None:
        raise errors.RequestError(msg='当前对话没有待执行的前端工具调用')
    response = message_history[response_index]
    assert isinstance(response, ModelResponse)
    frontend_calls = (response.metadata or {}).get('ag_ui_frontend_tool_calls', {})
    if not isinstance(frontend_calls, dict):
        raise errors.RequestError(msg='前端工具调用记录非法')
    resolved_ids = {
        part.tool_call_id
        for message in message_history[response_index + 1 :]
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart) and part.tool_call_id
    }
    pending_calls = {
        part.tool_call_id: part.tool_name
        for part in response.parts
        if isinstance(part, ToolCallPart)
        and frontend_calls.get(part.tool_call_id) == part.tool_name
        and part.tool_call_id not in resolved_ids
    }
    received: set[str] = set()
    for message in tool_messages:
        if message.tool_call_id not in pending_calls or message.tool_call_id in received:
            raise errors.RequestError(msg='前端工具结果与待执行调用不一致')
        received.add(message.tool_call_id)

    parsed_messages = AGUIAdapter.load_messages(
        [*AGUIAdapter.dump_messages([response], preserve_file_data=True), *tool_messages],
        preserve_file_data=True,
    )
    tool_errors = {message.tool_call_id: message.error for message in tool_messages if message.error}
    results = DeferredToolResults()
    for message in parsed_messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if not isinstance(part, ToolReturnPart) or part.tool_call_id not in received:
                continue
            results.calls[part.tool_call_id] = (
                ToolReturn(part.content)
                if part.outcome == 'success'
                else ToolFailed(tool_errors.get(part.tool_call_id) or str(part.content))
            )
    return results


def validate_deferred_tool_results(
    *, message_history: Sequence[ModelMessage], results: DeferredToolResults
) -> DeferredToolResults:
    """用持久化的原生请求校验审批和外部执行结果各自对应的调用"""
    response = next((message for message in reversed(message_history) if isinstance(message, ModelResponse)), None)
    recorded = (response.metadata or {}).get(_DEFERRED_REQUESTS_KEY) if response is not None else None
    if recorded is None:
        # 旧记录由 AG-UI 服务端历史和前端工具标记校验
        return results
    try:
        requests = _DEFERRED_REQUESTS_ADAPTER.validate_python(recorded)
        return requests.build_results(
            approvals=results.approvals, calls=results.calls, metadata=results.metadata, answered_by=results.answered_by
        )
    except ValueError as exc:
        raise errors.RequestError(msg='工具结果与本轮待处理调用不一致，请刷新对话后重试') from exc
