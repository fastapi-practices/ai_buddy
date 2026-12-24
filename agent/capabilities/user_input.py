from asyncio import TaskGroup
from dataclasses import dataclass, replace
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai import CallDeferred, CapabilityEvent, RunContext
from pydantic_ai.capabilities import CombinedCapability, HandleDeferredToolCalls, Toolset
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import DeferredToolRequests, DeferredToolResults, ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from backend.plugin.ai_buddy.agent.capabilities.base import function_tools_allowed
from backend.plugin.ai_buddy.agent.capabilities.sandbox_tools import sandbox_tools_enabled
from backend.plugin.ai_buddy.agent.input_requests import wait_for_input
from backend.plugin.ai_buddy.agent.tool_policy import resolve_tool_policy
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.enums import AIBuddyAgentMode, AIBuddyChatGenerationType, AIBuddyOrigin, AIBuddyToolPolicy
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam
from backend.plugin.ai_buddy.schema.input_request import AIBuddyInputQuestion


@dataclass(kw_only=True)
class BuddyUserInputEvent(
    CapabilityEvent,
    namespace='buddy_input',
    name='request',
):
    """公开问题和状态，禁止携带秘密答案"""

    request: dict[str, Any]


def ask_user(ctx: RunContext[ChatAgentDeps], title: str, questions: list[AIBuddyInputQuestion]) -> dict[str, Any]:
    """
    向用户提出最多十个文本、单选或多选问题并等待回复；不得索取密码和密钥

    :param ctx: 运行上下文
    :param title: 标题
    :param questions: 问题列表
    :return:
    """
    if not ctx.deps.conversation_id:
        return {'cancelled': True, 'reason': '当前运行没有可交互的对话'}
    del title, questions
    raise CallDeferred(kind='question')


async def answer_user_questions(
    ctx: RunContext[ChatAgentDeps], requests: DeferredToolRequests
) -> DeferredToolResults | None:
    """
    通过工作会话等待用户答复，只处理本能力提出的问题

    :param ctx: 运行上下文
    :param requests: 当前批次的待决工具调用
    :return:
    """
    calls = [
        call
        for call in requests.calls
        if call.tool_name == ask_user.__name__ and requests.kind(call.tool_call_id) == 'question'
    ]
    if not calls:
        return None
    conversation_id = ctx.deps.conversation_id
    publish = ctx.deps.publish_user_input
    if not conversation_id or publish is None:
        return requests.build_results(calls={call.tool_call_id: {'cancelled': True} for call in calls})
    question_list = TypeAdapter(list[AIBuddyInputQuestion])

    async def answer(call: ToolCallPart) -> dict[str, Any]:
        """
        等待单次工具调用的答复

        :param call: 待答复的工具调用
        :return:
        """
        args = requests.validated_args[call.tool_call_id]
        result = await wait_for_input(
            conversation_id=conversation_id,
            title=args['title'],
            questions=question_list.validate_python(args['questions']),
            emit=publish,
            tool_call_id=call.tool_call_id,
        )
        return {'cancelled': True} if result is None else {'answers': result}

    async with TaskGroup() as group:
        pending = {call.tool_call_id: group.create_task(answer(call)) for call in calls}
    return requests.build_results(calls={call_id: task.result() for call_id, task in pending.items()})


def build_user_input_capability(ctx: CapabilityContext) -> CapabilityResult:
    """
    为有归属的工作会话开放结构化问答

    :param ctx: 运行上下文
    :return:
    """
    if (
        ctx.user_id is None
        or not ctx.conversation_id
        or ctx.forwarded_props.generation_type != AIBuddyChatGenerationType.text
        or not function_tools_allowed(
            adapter=ctx.adapter, supports_tools=ctx.supports_tools, has_builtin_tools=ctx.has_builtin_tools
        )
    ):
        return CapabilityResult(capability=None)
    toolset: FunctionToolset[ChatAgentDeps] = FunctionToolset[ChatAgentDeps]()
    toolset.tool(ask_user)
    if (
        ctx.origin == AIBuddyOrigin.web
        and isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam)
        and ctx.forwarded_props.agent_mode == AIBuddyAgentMode.work
    ):
        cloud_available = (
            sandbox_tools_enabled(ctx)
            and resolve_tool_policy(tool_name='bash', policies=ctx.forwarded_props.tool_policies)
            != AIBuddyToolPolicy.deny
        )

        def prepare_local_shell(run_ctx: RunContext[ChatAgentDeps], tool_def: ToolDefinition) -> ToolDefinition | None:
            """仅在当前桌面端声明工具时提供与本机匹配的命令语法"""
            shell = run_ctx.deps.desktop_shell
            if shell is None:
                return None
            syntax = 'Windows PowerShell，支持多行脚本' if shell == 'powershell' else 'POSIX /bin/sh'
            return replace(tool_def, description=f'{tool_def.description}。使用 {syntax}。')

        @toolset.tool(prepare=prepare_local_shell, sequential=True)
        async def local_shell(run_ctx: RunContext[ChatAgentDeps], command: str) -> dict[str, Any]:
            """
            仅在用户明确要求本机执行时请求桌面端在当前会话授权的工作目录运行命令，默认离线

            :param run_ctx: 运行上下文
            :param command: 使用本轮指定的命令语法，不得包含密钥，最多 4096 字符
            :return:
            """
            deps = run_ctx.deps
            shell = deps.desktop_shell
            if shell is None or not deps.conversation_id or deps.publish_user_input is None:
                return {'cancelled': True}
            if not command.strip() or len(command) > 4096:
                return {'error': '请输入 1 至 4096 字符的命令'}
            command = command.replace('\r\n', '\n')
            if '\r' in command or '\x00' in command:
                return {'error': '命令包含不支持的控制字符'}
            result = await wait_for_input(
                conversation_id=deps.conversation_id,
                title='本地沙箱',
                questions=[],
                local_command=(shell, command, cloud_available),
                emit=deps.publish_user_input,
                tool_call_id=run_ctx.tool_call_id,
            )
            if result == {'use_cloud': 'yes'}:
                return {
                    'use_cloud': True,
                    'instruction': '用户选择改用云端，请按 bash 工具策略重新组织命令。本地文件不会同步。',
                }
            return result if isinstance(result, dict) else {'cancelled': True}

    return CapabilityResult(
        capability=CombinedCapability([Toolset(toolset), HandleDeferredToolCalls(answer_user_questions)]),
        introduces_function_tool_source=True,
    )
