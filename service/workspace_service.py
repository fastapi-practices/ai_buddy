import hashlib
import re

from fastapi import UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.enums import StatusType
from backend.common.exception import errors
from backend.core.conf import settings
from backend.plugin.ai_buddy.crud.crud_workspace import ai_buddy_workspace_dao
from backend.plugin.ai_buddy.crud.crud_workspace_file import ai_buddy_workspace_file_dao
from backend.plugin.ai_buddy.enums import AIBuddyWorkspaceFileState
from backend.plugin.ai_buddy.model import AIBuddyWorkspace, AIBuddyWorkspaceFile
from backend.plugin.ai_buddy.utils.workspace import normalize_workspace_path, validate_workspace_id
from backend.plugin.s3.crud.crud_storage import s3_storage_dao
from backend.plugin.s3.utils.file_ops import get_bytes, put_bytes

_SHA256_PATTERN = re.compile(r'^[0-9a-f]{64}$')
_MEDIA_TYPE_PATTERN = re.compile(r'^[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+$')
_OBJECT_KEY_MAX_LENGTH = 1024
_CLOUD_BACKEND = 'cloud'


class AIBuddyWorkspaceService:
    """AI 交付工作区服务类，仅承载服务端沙箱产物的云端交付存储"""

    @staticmethod
    async def get(*, db: AsyncSession, user_id: int, workspace_id: str, for_update: bool = False) -> AIBuddyWorkspace:
        """
        获取当前用户工作区

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param for_update: 是否锁定记录
        :return:
        """
        normalized_workspace_id = validate_workspace_id(workspace_id.strip())
        workspace = await ai_buddy_workspace_dao.get(db, user_id, normalized_workspace_id, for_update=for_update)
        if workspace is None:
            raise errors.NotFoundError(msg='工作区不存在')
        return workspace

    async def get_or_create_cloud(
        self, *, db: AsyncSession, user_id: int, workspace_id: str, name: str
    ) -> AIBuddyWorkspace:
        """
        获取当前用户的云端交付工作区，不存在时创建

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param name: 创建时使用的工作区名称
        :return:
        """
        workspace = await ai_buddy_workspace_dao.get(db, user_id, workspace_id)
        if workspace is None:
            try:
                async with db.begin_nested():
                    workspace = await ai_buddy_workspace_dao.create(
                        db,
                        user_id=user_id,
                        workspace_id=workspace_id,
                        name=name,
                        backend=_CLOUD_BACKEND,
                        object_prefix=f'ai_buddy/workspaces/{user_id}/{workspace_id}',
                    )
            except IntegrityError as exc:
                raise errors.ConflictError(msg='工作区已由其他请求创建，请刷新后重试') from exc
        if workspace.backend != _CLOUD_BACKEND:
            raise errors.RequestError(msg='工作区不是云端后端')
        return workspace

    async def upload_bytes(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        workspace_id: str,
        relative_path: str,
        file: UploadFile,
        expected_revision: int | None = None,
    ) -> AIBuddyWorkspaceFile:
        """
        上传工作区文件字节并按文件版本提交清单

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param relative_path: 相对路径
        :param file: 文件内容
        :param expected_revision: 期望文件版本
        :return:
        """
        workspace = await self.get(db=db, user_id=user_id, workspace_id=workspace_id, for_update=True)
        if workspace.backend != _CLOUD_BACKEND:
            raise errors.RequestError(msg='只有云端交付工作区可以读写文件')
        normalized_path = normalize_workspace_path(relative_path)
        existing = await ai_buddy_workspace_file_dao.get(db, user_id, workspace.workspace_id, normalized_path)
        self._validate_upload_revision(existing=existing, expected_revision=expected_revision)

        data, digest = await self._read_workspace_file(file=file)
        mime_type = (file.content_type or 'application/octet-stream').split(';', 1)[0].strip()
        if _MEDIA_TYPE_PATTERN.fullmatch(mime_type) is None:
            raise errors.RequestError(msg='文件媒体类型非法')
        object_key = f'{workspace.object_prefix}/objects/{digest}/{normalized_path}'
        self._validate_object_key(
            object_key=object_key,
            object_prefix=workspace.object_prefix,
            relative_path=normalized_path,
        )
        storage = await s3_storage_dao.get_default(db)
        if storage is None:
            raise errors.RequestError(msg='未配置默认 S3 存储')
        if (
            existing is not None
            and existing.state != AIBuddyWorkspaceFileState.deleted
            and existing.size == len(data)
            and existing.sha256 == digest
            and existing.mime_type == mime_type
            and existing.storage_id == storage.id
        ):
            return existing

        await put_bytes(storage, object_key, data)
        if existing is None:
            try:
                created = await ai_buddy_workspace_file_dao.create(
                    db,
                    user_id=user_id,
                    workspace_id=workspace.workspace_id,
                    relative_path=normalized_path,
                    object_key=object_key,
                    storage_id=storage.id,
                    size=len(data),
                    sha256=digest,
                    mime_type=mime_type,
                    state=AIBuddyWorkspaceFileState.ready.value,
                )
            except IntegrityError as exc:
                raise errors.ConflictError(msg='工作区文件已由其他请求创建，请刷新后重试') from exc
            workspace.revision += 1
            return created

        payload = {
            'object_key': object_key,
            'storage_id': storage.id,
            'size': len(data),
            'sha256': digest,
            'mime_type': mime_type,
            'state': AIBuddyWorkspaceFileState.ready.value,
            'revision': existing.revision + 1,
        }
        updated = await ai_buddy_workspace_file_dao.update_if_revision(db, existing.id, existing.revision, payload)
        if updated == 0:
            raise errors.ConflictError(msg='文件版本已变化，请刷新后重试')
        for key, value in payload.items():
            setattr(existing, key, value)
        workspace.revision += 1
        return existing

    async def download_bytes(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        workspace_id: str,
        relative_path: str,
    ) -> tuple[bytes, AIBuddyWorkspaceFile]:
        """
        下载工作区文件字节并校验清单摘要

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param relative_path: 相对路径
        :return:
        """
        workspace = await self.get(db=db, user_id=user_id, workspace_id=workspace_id)
        if workspace.backend != _CLOUD_BACKEND:
            raise errors.RequestError(msg='只有云端交付工作区可以读写文件')
        normalized_path = normalize_workspace_path(relative_path)
        file = await ai_buddy_workspace_file_dao.get(db, user_id, workspace.workspace_id, normalized_path)
        if file is None or file.state == AIBuddyWorkspaceFileState.deleted or not file.object_key:
            raise errors.NotFoundError(msg='工作区文件不存在')
        self._validate_object_key(
            object_key=file.object_key,
            object_prefix=workspace.object_prefix,
            relative_path=normalized_path,
        )
        if file.size is None or file.sha256 is None:
            raise errors.RequestError(msg='工作区文件清单缺少完整校验信息')
        storage = (
            await s3_storage_dao.get(db, file.storage_id) if file.storage_id else await s3_storage_dao.get_default(db)
        )
        if storage is None or storage.status != StatusType.enable.value:
            raise errors.NotFoundError(msg='工作区文件存储不可用')
        try:
            data = await get_bytes(storage, file.object_key)
        except Exception as exc:
            raise errors.NotFoundError(msg='工作区文件对象不存在') from exc
        if file.size != len(data):
            raise errors.RequestError(msg='工作区文件对象大小校验失败')
        if file.sha256 != hashlib.sha256(data).hexdigest():
            raise errors.RequestError(msg='工作区文件对象摘要校验失败')
        return data, file

    @staticmethod
    def _validate_object_key(*, object_key: str | None, object_prefix: str, relative_path: str) -> str | None:
        """
        校验文件对象键归属于工作区前缀

        :param object_key: 对象键
        :param object_prefix: 对象前缀
        :param relative_path: 相对路径
        :return:
        """
        if object_key is None:
            return None
        if len(object_key) > _OBJECT_KEY_MAX_LENGTH:
            raise errors.RequestError(msg='文件对象键过长')
        logical_key = f'{object_prefix}/{relative_path}'
        content_prefix = f'{object_prefix}/objects/'
        content_key = object_key.removeprefix(content_prefix)
        content_parts = content_key.split('/', 1)
        is_content_key = (
            object_key.startswith(content_prefix)
            and len(content_parts) == 2
            and _SHA256_PATTERN.fullmatch(content_parts[0]) is not None
            and content_parts[1] == relative_path
        )
        if object_key != logical_key and not is_content_key:
            raise errors.RequestError(msg='文件对象键不属于当前工作区')
        return object_key

    @staticmethod
    def _validate_upload_revision(*, existing: AIBuddyWorkspaceFile | None, expected_revision: int | None) -> None:
        """
        校验工作区文件上传的 CAS 版本

        :param existing: 已有文件记录
        :param expected_revision: 期望文件版本
        :return:
        """
        if existing is None:
            if expected_revision not in (None, 0):
                raise errors.ConflictError(msg='新工作区文件版本必须为 0')
            return
        if expected_revision is None:
            raise errors.ConflictError(msg='更新工作区文件必须提供文件版本')
        if expected_revision != existing.revision:
            raise errors.ConflictError(msg='文件版本已变化，请刷新后重试')

    @staticmethod
    async def _read_workspace_file(*, file: UploadFile) -> tuple[bytes, str]:
        """
        读取工作区文件并计算摘要

        :param file: 文件内容
        :return:
        """
        data = await file.read(settings.S3_UPLOAD_SIZE_MAX + 1)
        if len(data) > settings.S3_UPLOAD_SIZE_MAX:
            raise errors.RequestError(msg='工作区文件超过大小限制')
        return data, hashlib.sha256(data).hexdigest()


ai_buddy_workspace_service: AIBuddyWorkspaceService = AIBuddyWorkspaceService()
