import hashlib

import anyio

from opensandbox.config import ConnectionConfig
from opensandbox.exceptions import SandboxApiException, SandboxException
from opensandbox.manager import SandboxManager
from opensandbox.models.sandboxes import NetworkPolicy
from pydantic_ai.workspaces import WorkspaceError, WorkspaceRef, WorkspaceUnavailableError
from pydantic_ai_harness.opensandbox_sandbox import OpenSandbox, OpenSandboxBackend

from backend.common.exception import errors
from backend.common.log import log
from backend.core.conf import settings
from backend.database.db import async_db_session
from backend.plugin.ai_buddy.agent.sandbox.workspace import WORKSPACE_ROOT, OpenSandboxWorkspace
from backend.plugin.ai_buddy.crud.crud_sandbox_workspace import ai_buddy_sandbox_workspace_dao
from backend.plugin.ai_buddy.utils.workspace import validate_workspace_id


def sandbox_unavailable_reason() -> str | None:
    """返回服务端沙箱不可用原因，已配置 OpenSandbox 服务地址时为空"""
    if settings.AI_BUDDY_OPENSANDBOX_DOMAIN.strip():
        return None
    return '未配置 OpenSandbox 服务地址'


def has_server_sandbox() -> bool:
    """判断服务端是否已配置可用的 OpenSandbox"""
    return sandbox_unavailable_reason() is None


def _connection_config() -> ConnectionConfig:
    """构建 OpenSandbox 连接配置"""
    reason = sandbox_unavailable_reason()
    if reason:
        raise errors.RequestError(msg=reason)
    return ConnectionConfig(
        domain=settings.AI_BUDDY_OPENSANDBOX_DOMAIN.strip(),
        api_key=settings.AI_BUDDY_OPENSANDBOX_API_KEY.strip() or None,
        protocol=settings.AI_BUDDY_OPENSANDBOX_PROTOCOL,
        use_server_proxy=True,
    )


def _workspace_prefix() -> str:
    """按部署和运行时隔离登记，避免升级或切换服务端时接回旧实例"""
    config = _connection_config()
    endpoint = hashlib.sha256(f'{config.protocol}://{config.domain}'.encode()).hexdigest()[:16]
    return f'kata:{endpoint}:'


async def _attach_opensandbox(sandbox_ref: str, *, conversation_id: str, user_id: int) -> OpenSandboxWorkspace | None:
    """
    接回 OpenSandbox 实例，已暂停则恢复并续期，实例已不存在返回空

    :param sandbox_ref: 沙箱实例 ID
    :param conversation_id: 对话 ID
    :param user_id: 用户 ID
    :return:
    """
    config = _connection_config()
    manager = await SandboxManager.create(connection_config=config)
    try:
        info = await manager.get_sandbox_info(sandbox_ref)
        state = info.status.state.lower()
        if state in {'stopping', 'deleting', 'terminated', 'failed'}:
            return None
        if state == 'paused':
            await manager.resume_sandbox(sandbox_ref)
    except SandboxApiException as exc:
        if exc.status_code == 404:
            return None
        raise
    finally:
        await manager.close()
    workspace = OpenSandbox(
        connection=config,
        working_dir=WORKSPACE_ROOT,
        sandbox_timeout=settings.AI_BUDDY_AGENT_SANDBOX_TIMEOUT_MINUTES * 60,
    ).backend(WorkspaceRef(provider='opensandbox', id=sandbox_ref))
    try:
        client = await workspace.get_sandbox()
    except BaseException as exc:
        await workspace.aclose()
        cause = exc.__cause__
        if (
            isinstance(exc, WorkspaceUnavailableError)
            and isinstance(cause, SandboxApiException)
            and cause.status_code == 404
        ):
            return None
        raise
    return OpenSandboxWorkspace(client, workspace=workspace, conversation_id=conversation_id, user_id=user_id)


async def _create_opensandbox(*, conversation_id: str, user_id: int) -> tuple[OpenSandboxWorkspace, str]:
    """
    新建默认禁止出网的 OpenSandbox 实例

    :param conversation_id: 对话 ID
    :param user_id: 用户 ID
    :return:
    """
    workspace = OpenSandboxBackend(
        image=settings.AI_BUDDY_AGENT_SANDBOX_IMAGE,
        working_dir=WORKSPACE_ROOT,
        sandbox_timeout=settings.AI_BUDDY_AGENT_SANDBOX_TIMEOUT_MINUTES * 60,
        resource={'cpu': settings.AI_BUDDY_AGENT_SANDBOX_CPU, 'memory': settings.AI_BUDDY_AGENT_SANDBOX_MEMORY},
        network_policy=NetworkPolicy(default_action='deny', egress=[]),
        connection=_connection_config(),
    )
    try:
        client = await workspace.get_sandbox()
    except BaseException:
        with anyio.CancelScope(shield=True):
            await workspace.aclose()
            if workspace.ref is not None:
                await _destroy(workspace.ref.id)
        raise
    sandbox = OpenSandboxWorkspace(client, workspace=workspace, conversation_id=conversation_id, user_id=user_id)
    return sandbox, client.id


async def _destroy(sandbox_ref: str) -> None:
    """
    销毁登记对应的 OpenSandbox 实例，已经不存在视为成功，其他失败只记录警告，避免阻断重建和删除

    :param sandbox_ref: 沙箱实例 ID
    :return:
    """
    try:
        await OpenSandbox(connection=_connection_config()).destroy(WorkspaceRef(provider='opensandbox', id=sandbox_ref))
    except (SandboxException, WorkspaceError, errors.BaseExceptionError) as exc:
        log.warning(f'销毁沙箱失败 ref={sandbox_ref}: {exc!r}')


async def open_sandbox(*, conversation_id: str, user_id: int) -> OpenSandboxWorkspace:
    """
    为对话打开 OpenSandbox 沙箱：优先接回登记的沙箱，沙箱已被删除时重建并保存新的引用

    :param conversation_id: 对话 ID
    :param user_id: 用户 ID
    :return:
    """
    validate_workspace_id(conversation_id)
    if user_id <= 0:
        raise errors.RequestError(msg='沙箱用户无效')
    reason = sandbox_unavailable_reason()
    if reason is not None:
        raise errors.RequestError(msg=f'服务端沙箱当前不可用：{reason}')
    async with async_db_session.begin() as db:
        stored = await ai_buddy_sandbox_workspace_dao.get(db, user_id, conversation_id)
    prefix = _workspace_prefix()
    sandbox = None
    if stored is not None and stored.sandbox_ref.startswith(prefix):
        sandbox_ref = stored.sandbox_ref.removeprefix(prefix)
        sandbox = await _attach_opensandbox(sandbox_ref, conversation_id=conversation_id, user_id=user_id)
        if sandbox is None:
            await _destroy(sandbox_ref)
    if sandbox is None:
        sandbox, ref = await _create_opensandbox(conversation_id=conversation_id, user_id=user_id)
        try:
            async with async_db_session.begin() as db:
                await ai_buddy_sandbox_workspace_dao.save(
                    db,
                    await ai_buddy_sandbox_workspace_dao.get(db, user_id, conversation_id),
                    user_id=user_id,
                    conversation_id=conversation_id,
                    sandbox_ref=prefix + ref,
                )
        except BaseException:
            with anyio.CancelScope(shield=True):
                try:
                    await sandbox.stop()
                finally:
                    await _destroy(ref)
            raise
    return sandbox


async def destroy_conversation_sandbox(*, user_id: int, conversation_id: str) -> None:
    """
    销毁对话沙箱并删除登记，删除对话时调用，即使沙箱不在本进程也能按登记销毁

    :param user_id: 用户 ID
    :param conversation_id: 对话 ID
    :return:
    """
    async with async_db_session.begin() as db:
        record = await ai_buddy_sandbox_workspace_dao.get(db, user_id, conversation_id)
        if record is not None:
            if has_server_sandbox() and record.sandbox_ref.startswith(prefix := _workspace_prefix()):
                await _destroy(record.sandbox_ref.removeprefix(prefix))
            await ai_buddy_sandbox_workspace_dao.delete(db, record)
