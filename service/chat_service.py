from dataclasses import replace

import anyio

from ag_ui.core import RunAgentInput, ToolMessage, UserMessage
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse

from backend.common.context import ctx
from backend.common.exception import errors
from backend.common.log import log
from backend.database.db import async_db_session, uuid4_str
from backend.plugin.ai_buddy.agent.inputs import build_run_context, decode_input_messages, sanitize_input_messages
from backend.plugin.ai_buddy.agent.runs import abort_prepared_run, activate_run
from backend.plugin.ai_buddy.agent.session_factory import open_chat_session
from backend.plugin.ai_buddy.crud.crud_follow_up import ai_buddy_follow_up_dao
from backend.plugin.ai_buddy.crud.crud_message import ai_buddy_message_dao
from backend.plugin.ai_buddy.dataclasses import CompletionPersistenceContext
from backend.plugin.ai_buddy.enums import AIBuddyMessageRole, AIBuddyMessageStatus, AIBuddyOrigin
from backend.plugin.ai_buddy.schema.chat import (
    AIBuddyChatCompletionParam,
    AIBuddyChatForwardedPropsParam,
    AIBuddyForwardedPropsParam,
)
from backend.plugin.ai_buddy.security.permission_resolver import merge_tool_policies
from backend.plugin.ai_buddy.service.conversation_service import ai_buddy_conversation_service
from backend.plugin.ai_buddy.service.media_service import dump_model_message_payloads, encode_model_message_payloads
from backend.plugin.ai_buddy.service.message_converter import (
    build_chat_message_record,
    filter_history_model_messages,
    parse_current_turn_input,
)
from backend.plugin.ai_buddy.service.permission_service import ai_buddy_permission_service
from backend.plugin.ai_buddy.utils.turn_context import build_turn_context


class AIBuddyChatService:
    """AI 聊天服务类"""

    async def run_completion(  # ruff: ignore[complex-structure]
        self,
        *,
        user_id: int,
        run_input: RunAgentInput,
        assistant_id: int | None,
        forwarded_props: AIBuddyForwardedPropsParam,
        accept: str | None,
        empty_message_error: str,
        origin: AIBuddyOrigin = AIBuddyOrigin.web,
        followup_id: int | None = None,
    ) -> StreamingResponse:
        """
        运行一轮流式生成

        :param user_id: 用户 ID
        :param run_input: AG-UI 运行请求
        :param assistant_id: 新建对话时的助手 ID
        :param forwarded_props: 扩展参数
        :param accept: Accept 请求头
        :param empty_message_error: 空消息错误文案
        :param origin: 消息来源
        :param followup_id: 持久跟进 ID，派发结果与本轮消息原子提交
        :return:
        """
        run_context = build_run_context(run_input=run_input, forwarded_props=forwarded_props)
        conversation_id = run_context.conversation_id
        forwarded_props = run_context.forwarded_props
        run_id = run_context.run_input.run_id
        continuing = bool(run_context.run_input.resume) or any(
            isinstance(message, ToolMessage) for message in run_context.run_input.messages
        )
        if continuing:
            current_messages, prompt, has_binary_input = [], '', False
        else:
            try:
                decoded_messages = decode_input_messages(messages=run_context.run_input.messages)
            except Exception as e:
                log.warning(f'聊天消息加载失败: {e}')
                raise errors.RequestError(msg='聊天消息格式非法') from e
            current_messages, prompt, has_binary_input = parse_current_turn_input(messages=decoded_messages)
            if not prompt and not has_binary_input:
                raise errors.RequestError(msg=empty_message_error)
        if isinstance(forwarded_props, AIBuddyChatForwardedPropsParam):
            async with async_db_session() as db:
                if forwarded_props.quote is not None and forwarded_props.quote.conversation_id is not None:
                    await ai_buddy_conversation_service.get_owned_conversation(
                        db=db, conversation_id=forwarded_props.quote.conversation_id, user_id=user_id
                    )
                forwarded_props = await self._resolve_tool_policies(
                    db=db,
                    user_id=user_id,
                    is_superuser=ctx.is_superuser,
                    forwarded_props=forwarded_props,
                )
            run_context = replace(
                run_context,
                forwarded_props=forwarded_props,
                run_input=run_context.run_input.model_copy(
                    update={'forwarded_props': forwarded_props.model_dump(mode='json')}
                ),
            )

        agent_session = None
        try:
            async with async_db_session() as db:
                agent_session, agent = await open_chat_session(
                    db=db,
                    forwarded_props=forwarded_props,
                    is_superuser=ctx.is_superuser,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    assistant_id=assistant_id,
                    origin=origin,
                )
            current_messages = sanitize_input_messages(
                agent=agent,
                run_input=run_context.run_input,
                messages=current_messages,
            )
            if not continuing:
                current_messages, prompt, has_binary_input = parse_current_turn_input(messages=current_messages)
                if not prompt and not has_binary_input:
                    raise errors.RequestError(msg=empty_message_error)
            payload_messages = await dump_model_message_payloads(current_messages)
            payload_messages = await encode_model_message_payloads(payload_messages, conversation_id=conversation_id)
            user_message_record = build_chat_message_record(
                role=AIBuddyMessageRole.user, model_messages=payload_messages
            )

            async with async_db_session.begin() as session:
                if continuing:
                    await ai_buddy_conversation_service.get_owned_conversation(
                        db=session,
                        conversation_id=conversation_id,
                        user_id=user_id,
                        for_update=True,
                    )
                await ai_buddy_conversation_service.prepare_completion(
                    db=session,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    forwarded_props=forwarded_props,
                    prompt=prompt,
                    assistant_id=assistant_id,
                    origin=origin,
                )
                turn_context = build_turn_context(forwarded_props=forwarded_props, origin=origin)
                if isinstance(forwarded_props, AIBuddyChatForwardedPropsParam):
                    forwarded_props = await self._resolve_tool_policies(
                        db=session,
                        user_id=user_id,
                        is_superuser=ctx.is_superuser,
                        forwarded_props=forwarded_props,
                    )
                    run_context = replace(
                        run_context,
                        forwarded_props=forwarded_props,
                        run_input=run_context.run_input.model_copy(
                            update={'forwarded_props': forwarded_props.model_dump(mode='json')}
                        ),
                    )
                    turn_context = build_turn_context(forwarded_props=forwarded_props, origin=origin)
                followup = None
                if followup_id is not None:
                    followup = await ai_buddy_follow_up_dao.get(session, followup_id)
                    if (
                        followup is None
                        or followup.deleted
                        or followup.user_id != user_id
                        or followup.conversation_id != conversation_id
                        or followup.run_id != run_id
                        or followup.status != 'dispatched'
                        or followup.dispatch_committed
                    ):
                        raise errors.ConflictError(msg='跟进派发认领已失效')
                next_message_index = await ai_buddy_message_dao.get_next_message_index(session, conversation_id)
                pending_branch = await ai_buddy_message_dao.consume_pending_branch(session, conversation_id)
                if pending_branch is not None:
                    turn_context['branch'] = pending_branch
                if not continuing:
                    client_message_id = next(
                        (message.id for message in reversed(run_context.run_input.messages) if message.role == 'user'),
                        None,
                    )
                    submitted = (
                        await ai_buddy_message_dao.get_by_client_message_id(session, conversation_id, client_message_id)
                        if client_message_id
                        else None
                    )
                    if submitted is not None and submitted.model_messages == user_message_record['model_messages']:
                        raise errors.ConflictError(msg='消息已提交，请同步对话后查看结果')
                    await ai_buddy_message_dao.create(
                        session,
                        {
                            'conversation_id': conversation_id,
                            'provider_id': forwarded_props.provider_id,
                            'model_id': forwarded_props.model_id,
                            'message_index': next_message_index,
                            'status': AIBuddyMessageStatus.success,
                            'origin': origin,
                            'client_message_id': client_message_id,
                            'turn_context': turn_context,
                            **user_message_record,
                        },
                    )
                assistant_message = await ai_buddy_message_dao.create(
                    session,
                    {
                        'conversation_id': conversation_id,
                        'provider_id': forwarded_props.provider_id,
                        'model_id': forwarded_props.model_id,
                        'message_index': next_message_index if continuing else next_message_index + 1,
                        'role': AIBuddyMessageRole.assistant,
                        'status': AIBuddyMessageStatus.pending,
                        'origin': origin,
                        'turn_context': turn_context,
                        'model_messages': [],
                    },
                )
                assistant_message_id = assistant_message.id
                if followup is not None:
                    followup.message_id = assistant_message_id
                    followup.dispatch_committed = True
                await ai_buddy_conversation_service.refresh_last_message(db=session, conversation_id=conversation_id)
                state = await ai_buddy_conversation_service.get_chat_state(
                    db=session,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    must_exist=True,
                    require_messages=True,
                )
                persistence = CompletionPersistenceContext(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    forwarded_props=forwarded_props,
                    title=state.conversation.title if state.conversation else prompt,
                    assistant_message_id=assistant_message_id,
                )
                response = await agent_session.stream(
                    user_id=user_id,
                    agent=agent,
                    run_context=run_context,
                    accept=accept,
                    message_history=filter_history_model_messages(state.model_messages),
                    persistence=persistence,
                )
            activate_run(conversation_id)
        except BaseException as exc:
            # 屏蔽取消：任务取消时仍完成客户端关闭，避免连接泄漏
            with anyio.CancelScope(shield=True):
                try:
                    await abort_prepared_run(conversation_id)
                except Exception as abort_exc:
                    log.warning(f'释放聊天任务租约失败: {abort_exc}')
                if agent_session is not None:
                    try:
                        await agent_session.aclose()
                    except Exception as close_exc:
                        log.warning(f'关闭模型供应商客户端失败: {close_exc}')
            if isinstance(exc, IntegrityError):
                raise errors.ConflictError(msg='当前对话已发生变化，请重试') from exc
            raise
        return response

    async def run_text_prompt(
        self,
        *,
        user_id: int,
        conversation_id: str,
        prompt: str,
        forwarded_props: AIBuddyForwardedPropsParam,
        origin: AIBuddyOrigin,
        assistant_id: int | None = None,
        accept: str | None = None,
    ) -> StreamingResponse:
        """
        用纯文本开工一轮，供 IM 通道和定时任务使用

        :param user_id: 用户 ID
        :param conversation_id: 对话 ID
        :param prompt: 用户文本
        :param forwarded_props: 扩展参数
        :param origin: 来源
        :param assistant_id: 助手 ID
        :param accept: Accept 请求头
        :return:
        """
        run_input = RunAgentInput(
            thread_id=conversation_id,
            run_id=uuid4_str(),
            messages=[UserMessage(id=uuid4_str(), content=prompt)],
            tools=[],
            context=[],
            forwarded_props=forwarded_props.model_dump(mode='json', by_alias=True),
        )
        return await self.run_completion(
            user_id=user_id,
            run_input=run_input,
            assistant_id=assistant_id,
            forwarded_props=forwarded_props,
            accept=accept,
            empty_message_error='提示词不能为空',
            origin=origin,
        )

    async def create_completion(
        self,
        *,
        user_id: int,
        obj: AIBuddyChatCompletionParam,
        accept: str | None,
    ) -> StreamingResponse:
        """
        创建流式对话

        :param user_id: 用户 ID
        :param obj: 请求体
        :param accept: Accept 请求头
        :return:
        """
        return await self.run_completion(
            user_id=user_id,
            run_input=obj,
            assistant_id=obj.forwarded_props.assistant_id,
            forwarded_props=obj.forwarded_props,
            accept=accept,
            empty_message_error='当前轮用户消息不能为空',
        )

    @staticmethod
    async def _resolve_tool_policies(
        *,
        db: AsyncSession,
        user_id: int,
        is_superuser: bool,
        forwarded_props: AIBuddyChatForwardedPropsParam,
    ) -> AIBuddyChatForwardedPropsParam:
        """
        合并服务端工具权限预设与本轮显式策略

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param is_superuser: 是否为超级管理员
        :param forwarded_props: 本轮扩展参数
        :return:
        """
        if forwarded_props.permission_profile_id is None:
            return forwarded_props
        profile_policies = await ai_buddy_permission_service.resolve_runtime_policies(
            db=db,
            profile_id=forwarded_props.permission_profile_id,
            user_id=user_id,
            is_superuser=is_superuser,
        )
        return forwarded_props.model_copy(
            update={
                'tool_policies': merge_tool_policies(
                    profile_policies=profile_policies,
                    runtime_policies=forwarded_props.tool_policies,
                )
            }
        )


ai_buddy_chat_service: AIBuddyChatService = AIBuddyChatService()
