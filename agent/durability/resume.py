import asyncio

from collections.abc import AsyncIterator, Callable

import anyio

from ag_ui.core import BaseEvent, RunAgentInput, RunErrorEvent, RunFinishedEvent, StateSnapshotEvent
from pydantic_ai_harness.step_persistence import ContinuableSnapshot

from backend.common.log import log
from backend.database.db import async_db_session
from backend.plugin.ai_buddy.agent.ag_ui import BuddyAGUIAdapter
from backend.plugin.ai_buddy.agent.durability.recovery import RecoveryContext
from backend.plugin.ai_buddy.agent.run_store import shared_chat_run_store
from backend.plugin.ai_buddy.agent.runs import ActiveChatRun, monitor_shared_run
from backend.plugin.ai_buddy.agent.session_factory import open_chat_session
from backend.plugin.ai_buddy.agent.stream import StreamLifecycle, build_persisted_lifecycle, observe_native_events
from backend.plugin.ai_buddy.crud.crud_message import ai_buddy_message_dao
from backend.plugin.ai_buddy.dataclasses import (
    ChatAgentDeps,
    CompletionPersistenceContext,
    RegenerationPersistenceContext,
)
from backend.plugin.ai_buddy.enums import AIBuddyMessageStatus, AIBuddyOrigin
from backend.plugin.ai_buddy.service.permission_service import ai_buddy_permission_service
from backend.plugin.ai_buddy.utils.ag_ui import encode_ag_ui_event
from backend.utils.timezone import timezone


async def _publish_events(
    *,
    conversation_id: str,
    run: ActiveChatRun,
    encode_event: Callable[[BaseEvent], str],
    event_stream: AsyncIterator[BaseEvent],
    lifecycle: StreamLifecycle,
    deps: ChatAgentDeps,
) -> None:
    """
    消费协议事件并写入 Redis 事件日志

    :param conversation_id: 对话 ID
    :param run: 当前运行句柄
    :param encode_event: 协议事件编码器
    :param event_stream: 协议事件流
    :param lifecycle: 流式回调生命周期
    :param deps: 当前运行共享状态
    :return:
    """
    terminal_event: str | None = None
    observed_events = observe_native_events(event_stream=event_stream, run_id=run.run_id, lifecycle=lifecycle)
    monitor = asyncio.create_task(monitor_shared_run(conversation_id=conversation_id, run=run))
    try:
        async for event in observed_events:
            if isinstance(event, RunFinishedEvent):
                await run.publish(encode_ag_ui_event(StateSnapshotEvent(snapshot=deps.state)))
            encoded = encode_event(event)
            if isinstance(event, RunErrorEvent | RunFinishedEvent):
                terminal_event = encoded
            else:
                await run.publish(encoded)
    except Exception as exc:
        lifecycle.record_error(exc)
        log.exception(f'容灾恢复事件流异常 conversation_id={conversation_id}: {exc}')
    finally:
        with anyio.CancelScope(shield=True):
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            try:
                await observed_events.aclose()
            finally:
                fallback = encode_ag_ui_event(RunErrorEvent(message=lifecycle.error_message or '对话事件流意外结束'))
                await run.publish(terminal_event or fallback)


async def _mark_interrupted(*, message_id: int) -> None:
    """
    把恢复失败的助手消息收敛为中断

    :param message_id: 助手消息 ID
    :return:
    """
    try:
        async with async_db_session.begin() as db:
            await ai_buddy_message_dao.update_pending(
                db,
                message_id,
                {'status': AIBuddyMessageStatus.interrupted},
            )
    except Exception as exc:
        log.warning(f'收敛容灾恢复失败消息异常 message_id={message_id}: {exc}')


async def resume_interrupted_run(*, context: RecoveryContext, snapshot: ContinuableSnapshot, run_id: str) -> bool:
    """
    从步骤快照续跑被中断的对话生成

    :param context: 恢复上下文
    :param snapshot: 已解码的最新步骤快照
    :param run_id: 恢复运行的运行 ID
    :return:
    """
    conversation_id = context.conversation_id
    agent_session = None
    succeeded = False
    try:
        origin = AIBuddyOrigin(context.origin)
        async with async_db_session() as db:
            pending = await ai_buddy_message_dao.get(db, context.assistant_message_id)
            if pending is None or pending.status != AIBuddyMessageStatus.pending:
                return False
            forwarded_props = await ai_buddy_permission_service.resolve_chat_policies(
                db=db,
                user_id=context.user_id,
                is_superuser=context.is_superuser,
                forwarded_props=context.forwarded_props,
                recovering=True,
            )
            agent_session, agent = await open_chat_session(
                db=db,
                forwarded_props=forwarded_props,
                is_superuser=context.is_superuser,
                user_id=context.user_id,
                conversation_id=conversation_id,
                origin=origin,
            )
        deps = ChatAgentDeps(
            user_id=context.user_id, conversation_id=conversation_id, assistant_message_id=context.assistant_message_id
        )
        run = ActiveChatRun(run_id=run_id, conversation_id=conversation_id)
        adapter = BuddyAGUIAdapter(
            agent=agent,
            run_input=RunAgentInput(thread_id=conversation_id, run_id=run_id, messages=[], tools=[], context=[]),
            allow_uploaded_files=True,
            preserve_file_data=True,
            manage_message_history='server',
            deps=deps,
            event_publisher=run.publish,
        )
        event_stream_handler = adapter.build_event_stream()
        await shared_chat_run_store.set_event_log_meta(
            conversation_id=conversation_id,
            run_id=run_id,
            media_type=event_stream_handler.content_type,
            headers=dict(event_stream_handler.response_headers or {}),
        )
        persistence = (
            CompletionPersistenceContext(
                conversation_id=conversation_id,
                user_id=context.user_id,
                forwarded_props=forwarded_props,
                assistant_message_id=context.assistant_message_id,
                title=context.title,
            )
            if context.regeneration is None
            else RegenerationPersistenceContext(
                conversation_id=conversation_id,
                user_id=context.user_id,
                forwarded_props=forwarded_props,
                assistant_message_id=context.assistant_message_id,
                plan=context.regeneration,
            )
        )
        checkpoint_messages = [message for message in snapshot.messages if message.run_id in context.attempt_ids]
        lifecycle = build_persisted_lifecycle(persistence=persistence, checkpoint_messages=checkpoint_messages)
        remaining = (context.deadline - timezone.now()).total_seconds()
        if remaining <= 0:
            await _mark_interrupted(message_id=context.assistant_message_id)
            return False
        event_stream = adapter.run_stream(
            timeout=remaining,
            deps=deps,
            message_history=snapshot.messages,
            conversation_id=conversation_id,
            run_id=run_id,
            cancellation_token=run.cancellation_token,
            on_complete=lifecycle.complete,
            on_cancel=lifecycle.cancel,
        )
        await _publish_events(
            conversation_id=conversation_id,
            run=run,
            encode_event=event_stream_handler.encode_event,
            event_stream=event_stream,
            lifecycle=lifecycle,
            deps=deps,
        )
        succeeded = lifecycle.succeeded
        if succeeded:
            log.info(f'容灾恢复已完成 conversation_id={conversation_id}')
    except Exception as exc:
        log.exception(f'容灾恢复失败 conversation_id={conversation_id}: {exc}')
        await _mark_interrupted(message_id=context.assistant_message_id)
    finally:
        try:
            await shared_chat_run_store.close_event_log(conversation_id=conversation_id, run_id=run_id)
            await shared_chat_run_store.release(conversation_id=conversation_id, run_id=run_id)
        except Exception as exc:
            log.warning(f'释放容灾恢复租约失败 conversation_id={conversation_id}: {exc}')
        if agent_session is not None:
            try:
                await agent_session.aclose()
            except Exception as exc:
                log.warning(f'关闭模型供应商客户端失败: {exc}')
    return succeeded
