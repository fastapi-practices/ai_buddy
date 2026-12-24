import asyncio

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import TypeAdapter, ValidationError

from backend.common.log import log
from backend.database.db import async_db_session, uuid4_str
from backend.plugin.ai_buddy.agent.durability.config import (
    DURABILITY_AGENT_NAME,
    RECOVERY_PROPS_KEY,
    durability_enabled,
    durability_recovery_enabled,
    durability_recovery_interval_seconds,
    durability_stale_seconds,
)
from backend.plugin.ai_buddy.agent.run_store import shared_chat_run_store
from backend.plugin.ai_buddy.agent.step_store import decode_snapshot
from backend.plugin.ai_buddy.crud.crud_message import ai_buddy_message_dao
from backend.plugin.ai_buddy.crud.crud_step_message import ai_buddy_step_message_dao
from backend.plugin.ai_buddy.crud.crud_step_run import ai_buddy_step_run_dao
from backend.plugin.ai_buddy.crud.crud_step_snapshot import ai_buddy_step_snapshot_dao
from backend.plugin.ai_buddy.dataclasses import RegenerationPlan
from backend.plugin.ai_buddy.enums import (
    AIBuddyChatGenerationType,
    AIBuddyMessageRole,
)
from backend.plugin.ai_buddy.model.message import AIBuddyMessage
from backend.plugin.ai_buddy.model.step_snapshot import AIBuddyStepSnapshot
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam
from backend.plugin.ai_buddy.utils.run_timeout import resolve_run_timeout
from backend.utils.timezone import timezone

_REGENERATION_PLAN_ADAPTER = TypeAdapter(RegenerationPlan)

_RECOVERY_LIMIT = 50
"""单轮巡检最多恢复的对话数量"""

_recovery_tasks: set[asyncio.Task[bool]] = set()
"""在途恢复任务，避免被垃圾回收"""


@dataclass(frozen=True, slots=True)
class RecoveryContext:
    """可恢复的对话运行上下文"""

    conversation_id: str
    user_id: int
    is_superuser: bool
    assistant_message_id: int
    title: str
    origin: str
    forwarded_props: AIBuddyChatForwardedPropsParam
    deadline: datetime
    snapshot: AIBuddyStepSnapshot
    attempt_ids: set[str]
    regeneration: RegenerationPlan | None = None


def _restore_params(
    *, message: AIBuddyMessage, metadata: dict[str, str]
) -> tuple[AIBuddyChatForwardedPropsParam, RegenerationPlan | None] | None:
    """
    只使用本轮运行参数和重生成计划，不用当前会话偏好替代缺失快照

    :param message: 本轮助手消息
    :param metadata: 最新运行元数据
    :return:
    """
    snapshot = metadata.get(RECOVERY_PROPS_KEY)
    if not isinstance(snapshot, str):
        return None
    turn_context = message.turn_context or {}
    try:
        props = AIBuddyChatForwardedPropsParam.model_validate_json(snapshot)
        regeneration = None
        if 'regeneration' in turn_context:
            regeneration = _REGENERATION_PLAN_ADAPTER.validate_python(turn_context['regeneration'])
    except ValidationError:
        log.warning(f'容灾运行参数或重生成计划无效，跳过自动恢复 message_id={message.id}')
        return None
    return props, regeneration


async def iter_stale_pending(*, before: datetime) -> AsyncIterator[list[AIBuddyMessage]]:
    """
    按主键分批巡检静默消息，跳过仍有执行租约的对话

    :param before: 最后更新时间上限
    :return:
    """
    after_id = 0
    while True:
        async with async_db_session() as db:
            rows = await ai_buddy_message_dao.get_stale_pending(
                db, before=before, after_id=after_id, limit=_RECOVERY_LIMIT
            )
        if not rows:
            break
        after_id = rows[-1].id
        active = await shared_chat_run_store.get_active_conversations(
            conversation_ids={row.conversation_id for row in rows}
        )
        if idle := [row for row in rows if row.conversation_id not in active]:
            yield idle
        if len(rows) < _RECOVERY_LIMIT:
            break


async def load_recovery_contexts(*, messages: Sequence[AIBuddyMessage]) -> dict[int, RecoveryContext]:
    """
    批量校验运行和快照，只有派发恢复任务时才读取消息正文

    :param messages: 本批无执行租约的待生成消息
    :return:
    """
    if not durability_enabled() or not durability_recovery_enabled():
        return {}
    candidates = {
        str(message.id): message
        for message in messages
        if message.role == AIBuddyMessageRole.assistant
        and (message.turn_context or {}).get('generation_type') == AIBuddyChatGenerationType.text
    }
    if not candidates:
        return {}

    async with async_db_session() as db:
        attempts = await ai_buddy_step_run_dao.get_recovery_runs(
            db,
            conversation_ids={message.conversation_id for message in candidates.values()},
            message_ids=set(candidates),
            agent_name=DURABILITY_AGENT_NAME,
        )
        latest = {}
        started = {}
        attempt_ids: dict[int, set[str]] = {}
        for run, user_id, is_superuser, title in attempts:
            metadata = run.run_metadata or {}
            message = candidates.get(metadata.get('assistant_message_id', ''))
            if message is None or message.conversation_id != run.conversation_id:
                continue
            # 最新尝试决定快照，第一次运行的起点决定整轮截止时间
            latest.setdefault(message.id, (message, run, user_id, is_superuser, title))
            started[message.id] = run.started_time
            if agent_run_id := metadata.get('agent_run_id'):
                attempt_ids.setdefault(message.id, set()).add(agent_run_id)
        snapshots = await ai_buddy_step_snapshot_dao.get_recovery_snapshots(
            db, {run.run_id for _, run, *_ in latest.values()}
        )

    contexts = {}
    for message, run, user_id, is_superuser, title in latest.values():
        snapshot = snapshots.get(run.run_id)
        if snapshot is None or snapshot.conversation_id not in (None, message.conversation_id):
            continue
        params = _restore_params(message=message, metadata=run.run_metadata or {})
        if params is None:
            continue
        forwarded_props, regeneration = params
        deadline = started[message.id] + timedelta(seconds=resolve_run_timeout(forwarded_props.run_timeout))
        if deadline <= timezone.now():
            continue

        contexts[message.id] = RecoveryContext(
            conversation_id=message.conversation_id,
            user_id=user_id,
            is_superuser=is_superuser,
            assistant_message_id=message.id,
            title=title or '',
            origin=str(message.origin or 'web'),
            forwarded_props=forwarded_props,
            deadline=deadline,
            snapshot=snapshot,
            attempt_ids=attempt_ids.get(message.id, set()),
            regeneration=regeneration,
        )
    return contexts


async def _recover_interrupted_runs() -> int:
    """
    扫描被中断的对话生成并派发恢复任务，返回派发数量

    :return:
    """
    # 延迟导入续跑模块，避免与恢复上下文模块循环引用
    from backend.plugin.ai_buddy.agent.durability.resume import resume_interrupted_run

    if not durability_enabled() or not durability_recovery_enabled():
        return 0
    stale_before = timezone.now() - timedelta(seconds=durability_stale_seconds())
    recovered = 0
    async for messages in iter_stale_pending(before=stale_before):
        contexts = await load_recovery_contexts(messages=messages)
        if not contexts:
            continue
        refs = {ref for context in contexts.values() for ref in context.snapshot.message_refs}
        async with async_db_session() as db:
            stored = {row.sha256: row.content for row in await ai_buddy_step_message_dao.get_by_sha256s(db, refs)}
        for context in contexts.values():
            conversation_id = context.conversation_id
            try:
                snapshot = await decode_snapshot(context.snapshot, stored)
            except Exception as exc:
                log.warning(f'读取容灾快照失败 conversation_id={conversation_id}: {exc}')
                continue
            run_id = uuid4_str()
            if not await shared_chat_run_store.claim(conversation_id=conversation_id, run_id=run_id):
                continue
            task = asyncio.create_task(
                resume_interrupted_run(context=context, snapshot=snapshot, run_id=run_id),
                name=f'ai-buddy-recovery-{conversation_id}',
            )
            _recovery_tasks.add(task)
            task.add_done_callback(_recovery_tasks.discard)
            recovered += 1
            log.info(f'已派发容灾恢复任务 conversation_id={conversation_id}')
            if recovered >= _RECOVERY_LIMIT:
                return recovered
    return recovered


async def recovery_loop() -> None:
    """周期扫描并恢复被中断的对话生成"""
    while True:
        try:
            recovered = await _recover_interrupted_runs()
            if recovered:
                log.info(f'已恢复 {recovered} 个被中断的对话生成')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(f'扫描容灾恢复任务失败: {exc}')
        await asyncio.sleep(durability_recovery_interval_seconds())
