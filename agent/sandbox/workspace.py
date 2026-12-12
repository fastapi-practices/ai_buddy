from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re

from datetime import UTC, datetime, timedelta
from posixpath import join, normpath
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

import anyio

from opensandbox.exceptions import SandboxApiException, SandboxConnectionException, SandboxTimeoutException
from opensandbox.models.execd import ExecutionHandlers, ExecutionInit, OutputMessage, RunCommandOpts
from opensandbox.models.filesystem import ContentReplaceEntry, DirectoryListEntry, MoveEntry, WriteEntry

from backend.common.exception import errors
from backend.core.conf import settings
from backend.plugin.ai_buddy.enums import AIBuddyCommandReason
from backend.plugin.ai_buddy.schema.command import COMMAND_OUTPUT_MAX_BYTES, AIBuddyCommandParam, AIBuddyCommandResult

if TYPE_CHECKING:
    from opensandbox import Sandbox
    from pydantic_ai_harness.opensandbox_sandbox import OpenSandboxBackend


WORKSPACE_ROOT = '/workspace'
INPUT_ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024


class WorkSandbox(Protocol):
    """工作模式的服务端沙箱"""

    cwd: str

    async def stop(self) -> None:
        """关闭沙箱资源"""
        ...

    async def list_entries(self, *, path: str = '.') -> list[dict[str, object]]:
        """
        列出工作区目录项

        :param path: 工作区相对路径
        :return:
        """
        ...

    async def read_file(
        self, *, path: str, offset: int = 0, limit: int | None = None, line_numbers: bool = True
    ) -> str:
        """
        读取工作区文件内容

        :param path: 文件路径
        :param offset: 起始行号
        :param limit: 最大行数
        :param line_numbers: 是否包含行号
        :return:
        """
        ...

    async def write_file(self, *, path: str, content: str) -> str:
        """
        写入工作区文件

        :param path: 文件路径
        :param content: 文件内容
        :return:
        """
        ...

    async def write_input_file(self, *, path: str, content: bytes) -> str:
        """
        将用户输入附件写入工作区 inbound 目录

        :param path: 工作区相对路径
        :param content: 文件内容
        :return:
        """
        ...

    async def read_bytes(self, *, path: str, max_bytes: int) -> bytes:
        """
        读取工作区文件原始字节，超过上限时拒绝读取

        :param path: 文件路径
        :param max_bytes: 字节数上限
        :return:
        """
        ...

    async def edit_file(self, *, path: str, old_text: str, new_text: str) -> str:
        """
        替换工作区文件内容

        :param path: 文件路径
        :param old_text: 待替换的原文本
        :param new_text: 替换后的新文本
        :return:
        """
        ...

    async def run_command(self, *, command: str, timeout: float | None = None) -> AIBuddyCommandResult:
        """
        执行受控命令并返回退出码、输出、耗时、截断和取消状态

        :param command: 已确认的命令
        :param timeout: 超时秒数
        :return:
        """
        ...


def resolve_sandbox_path(path: str) -> str:
    """
    将用户路径解析到沙箱工作区内，禁止逃逸

    :param path: 用户给出的路径
    :return:
    """
    raw = (path or '').strip() or '.'
    full = raw if raw.startswith('/') else join(WORKSPACE_ROOT, raw)
    normalized = normpath(full)
    if normalized != WORKSPACE_ROOT and not normalized.startswith(f'{WORKSPACE_ROOT}/'):
        raise errors.RequestError(msg='路径超出工作区')
    return normalized


def sandbox_relative_path(path: str) -> str:
    """
    将沙箱工作区绝对路径转换为相对路径

    :param path: 文件路径
    :return:
    """
    if path == WORKSPACE_ROOT:
        return '.'
    prefix = f'{WORKSPACE_ROOT}/'
    if path.startswith(prefix):
        return path[len(prefix) :]
    return path


class OpenSandboxWorkspace:
    """工作模式的 OpenSandbox 沙箱工作区"""

    def __init__(
        self,
        client: Sandbox,
        *,
        workspace: OpenSandboxBackend,
        conversation_id: str,
        user_id: int | None = None,
    ) -> None:
        """
        绑定远程沙箱客户端

        :param client: 客户端
        :param workspace: 管理连接生命周期的 SDK 工作区
        :param conversation_id: 对话 ID
        :param user_id: 用户 ID
        :return:
        """
        self._client = client
        self._workspace = workspace
        self._conversation_id = conversation_id
        self.cwd = WORKSPACE_ROOT
        self.user_id = user_id
        self._stopped = False

    async def stop(self) -> None:
        """关闭本进程的连接，沙箱实例保留供下一轮接回，销毁见 destroy_conversation_sandbox"""
        if self._stopped:
            return
        await self._workspace.aclose()
        self._stopped = True

    async def list_entries(self, *, path: str = '.') -> list[dict[str, object]]:
        """
        列出工作区目录项

        :param path: 相对路径
        :return:
        """
        target = resolve_sandbox_path(path)
        entries = await self._client.files.list_directory(DirectoryListEntry(path=target, depth=1))
        rows: list[dict[str, object]] = []
        for item in entries:
            is_dir = (item.entry_type or '').lower() in {'dir', 'directory'}
            rows.append({
                'path': sandbox_relative_path(item.path),
                'is_dir': is_dir,
                'size': None if is_dir else item.size,
            })
        return rows

    async def _file_info(self, target: str) -> Any:
        """
        读取文件元数据并拒绝目录，文件不存在时 SDK 抛出 404 而不是返回空

        :param target: 工作区内的绝对路径
        :return:
        """
        try:
            info = (await self._client.files.get_file_info([target])).get(target)
        except SandboxApiException as exc:
            if exc.status_code == 404:
                raise errors.RequestError(msg='文件不存在') from exc
            raise
        if info is None:
            raise errors.RequestError(msg='文件不存在')
        if (info.entry_type or '').lower() in {'dir', 'directory'}:
            raise errors.RequestError(msg='路径是目录，请指定文件')
        return info

    async def _require_text_size(self, target: str) -> None:
        """
        读取前按元数据拒绝目录和超限文件，避免把大文件整体拉进内存

        :param target: 工作区内的绝对路径
        :return:
        """
        info = await self._file_info(target)
        if info.size > settings.AI_BUDDY_AGENT_MAX_FILE_BYTES:
            raise errors.RequestError(msg='文件过大，请缩小范围或拆分读取')

    async def read_file(
        self, *, path: str, offset: int = 0, limit: int | None = None, line_numbers: bool = True
    ) -> str:
        """
        读取工作区文件

        :param path: 相对路径
        :param offset: 起始行，从 0 计
        :param limit: 最多返回行数
        :param line_numbers: 是否输出行号
        :return:
        """
        target = resolve_sandbox_path(path)
        await self._require_text_size(target)
        text = await self._client.files.read_file(target)
        if not line_numbers:
            lines = text.splitlines(keepends=True)
            start = max(offset, 0)
            end = None if limit is None else start + max(limit, 0)
            return ''.join(lines[start:end])
        lines = text.splitlines()
        start = max(offset, 0)
        end = len(lines) if limit is None else min(len(lines), start + max(limit, 0))
        numbered = [f'{index + 1}\t{line}' for index, line in enumerate(lines[start:end], start=start)]
        return '\n'.join(numbered)

    async def write_file(self, *, path: str, content: str) -> str:
        """
        写入工作区文件

        :param path: 相对路径
        :param content: 文件内容
        :return:
        """
        if len(content.encode('utf-8')) > settings.AI_BUDDY_AGENT_MAX_FILE_BYTES:
            raise errors.RequestError(msg='写入内容超过文件大小上限')
        target = resolve_sandbox_path(path)
        parent = normpath(join(target, '..'))
        if parent.startswith(WORKSPACE_ROOT):
            await self._client.files.create_directories([WriteEntry(path=parent, mode=755)])
        await self._client.files.write_file(target, content, mode=644)
        return f'已写入 {sandbox_relative_path(target)}'

    async def write_input_file(self, *, path: str, content: bytes) -> str:
        """
        通过 SDK 字节接口导入附件，临时写入成功后再替换目标

        :param path: 受限的 inbound 路径
        :param content: 附件原始字节
        :return:
        """
        digest = hashlib.sha256(content).hexdigest()
        if len(content) > INPUT_ATTACHMENT_MAX_BYTES or not re.fullmatch(
            rf'inbound/{digest}-[A-Za-z0-9][A-Za-z0-9._-]{{0,119}}', path
        ):
            raise errors.RequestError(msg='附件路径或大小无效')
        target = resolve_sandbox_path(path)
        temporary = f'{target}.{uuid4().hex}.tmp'
        await self._client.files.create_directories([WriteEntry(path=f'{WORKSPACE_ROOT}/inbound', mode=700)])
        try:
            await self._client.files.write_file(temporary, content, mode=600)
            await self._client.files.move_files([MoveEntry(src=temporary, dest=target)])
        finally:
            with contextlib.suppress(Exception):
                await self._client.files.delete_files([temporary])
        return json.dumps({'path': path, 'size': len(content), 'sha256': digest}, ensure_ascii=False)

    async def read_bytes(self, *, path: str, max_bytes: int) -> bytes:
        """
        读取工作区文件原始字节，先按元数据拒绝目录和超限文件

        :param path: 相对路径
        :param max_bytes: 字节数上限
        :return:
        """
        target = resolve_sandbox_path(path)
        info = await self._file_info(target)
        if info.size > max_bytes:
            raise errors.RequestError(msg='文件超过交付大小上限')
        return await self._client.files.read_bytes(target)

    async def edit_file(self, *, path: str, old_text: str, new_text: str) -> str:
        """
        精确替换工作区文件片段

        :param path: 相对路径
        :param old_text: 原文本
        :param new_text: 新文本
        :return:
        """
        target = resolve_sandbox_path(path)
        await self._require_text_size(target)
        text = await self._client.files.read_file(target)
        count = text.count(old_text)
        if count == 0:
            raise errors.RequestError(msg='未找到要替换的文本')
        if count > 1:
            raise errors.RequestError(msg='匹配到多处相同文本，请提供更精确的片段')
        updated = text.replace(old_text, new_text, 1)
        if len(updated.encode('utf-8')) > settings.AI_BUDDY_AGENT_MAX_FILE_BYTES:
            raise errors.RequestError(msg='编辑后内容超过文件大小上限')
        await self._client.files.replace_contents([
            ContentReplaceEntry(path=target, old_content=old_text, new_content=new_text)
        ])
        return f'已编辑 {sandbox_relative_path(target)}'

    async def run_command(self, *, command: str, timeout: float | None = None) -> AIBuddyCommandResult:
        """
        通过 SDK 原生事件有界收集命令输出和退出状态

        :param command: 已确认的命令
        :param timeout: 执行时限
        :return:
        """
        params = AIBuddyCommandParam(command=command)
        deadline = (
            min(timeout, settings.AI_BUDDY_AGENT_BASH_TIMEOUT_SECONDS)
            if timeout is not None
            else settings.AI_BUDDY_AGENT_BASH_TIMEOUT_SECONDS
        )
        started_at = datetime.now(UTC).isoformat()
        started = asyncio.get_running_loop().time()
        execution_id: str | None = None
        output: dict[str, list[str]] = {'stdout': [], 'stderr': []}
        output_bytes = 0
        truncated = False

        async def initialized(event: ExecutionInit) -> None:  # ruff: ignore[unused-async]
            """
            保留执行标识供限额或取消时中断进程

            :param event: 执行事件
            :return:
            """
            nonlocal execution_id
            execution_id = event.id

        async def capture(message: OutputMessage) -> None:  # ruff: ignore[unused-async]
            """
            累计两条输出流的 UTF-8 字节并在超限时停止读取

            :param message: 输出消息
            :return:
            """
            nonlocal output_bytes, truncated
            encoded = message.text.encode()
            available = COMMAND_OUTPUT_MAX_BYTES - output_bytes
            output['stderr' if message.is_error else 'stdout'].append(encoded[:available].decode(errors='ignore'))
            output_bytes += min(len(encoded), available)
            if len(encoded) > available:
                truncated = True
                raise errors.RequestError(msg='命令输出超过 512 KiB，已停止收集并请求中断命令')

        result = None
        exit_code = None
        reason = AIBuddyCommandReason.execution_error
        try:
            async with asyncio.timeout(deadline):
                result = await self._client.commands.run(
                    params.command,
                    opts=RunCommandOpts(
                        working_directory=WORKSPACE_ROOT,
                        timeout=timedelta(seconds=deadline),
                    ),
                    handlers=ExecutionHandlers(
                        on_init=initialized, on_stdout=capture, on_stderr=capture, skip_accumulation=True
                    ),
                )
            exit_code = result.exit_code if result.exit_code is not None and result.exit_code >= 0 else None
            # execd 正常非零退出只发送 CommandExecError，SDK 已将其转换为原生退出码
            completed = exit_code is not None and (
                result.error is None or (result.error.name == 'CommandExecError' and exit_code > 0)
            )
            reason = AIBuddyCommandReason.completed if completed else AIBuddyCommandReason.execution_error
        except (TimeoutError, SandboxTimeoutException):
            reason = AIBuddyCommandReason.deadline
        except SandboxConnectionException:
            reason = AIBuddyCommandReason.connection_error
        except Exception:
            reason = AIBuddyCommandReason.output_limit if truncated else AIBuddyCommandReason.execution_error
        finally:
            duration_ms = int((asyncio.get_running_loop().time() - started) * 1000)
            if result is None and execution_id:
                with contextlib.suppress(Exception):
                    with anyio.move_on_after(3, shield=True):
                        await self._client.commands.interrupt(execution_id)

        return AIBuddyCommandResult(
            command=params.command,
            exit_code=exit_code,
            stdout=''.join(output['stdout']),
            stderr=''.join(output['stderr']),
            reason=AIBuddyCommandReason.output_limit if truncated else reason,
            started_at=started_at,
            duration_ms=duration_ms,
            truncated=truncated,
            output_complete=reason == AIBuddyCommandReason.completed and not truncated,
            result_available=result is not None,
        )
