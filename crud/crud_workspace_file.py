import sqlalchemy as sa

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model.workspace_file import AIBuddyWorkspaceFile


class CRUDAIBuddyWorkspaceFile(CRUDPlus[AIBuddyWorkspaceFile]):
    """AI 交付工作区文件清单数据库操作类"""

    async def get(
        self,
        db: AsyncSession,
        user_id: int,
        workspace_id: str,
        relative_path: str,
    ) -> AIBuddyWorkspaceFile | None:
        """
        获取工作区文件清单

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param relative_path: 相对路径
        :return:
        """
        return await self.select_model_by_column(
            db,
            user_id=user_id,
            workspace_id=workspace_id,
            relative_path=relative_path,
            deleted=0,
        )

    async def create(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        workspace_id: str,
        relative_path: str,
        object_key: str,
        storage_id: int,
        size: int,
        sha256: str,
        mime_type: str,
        state: str,
    ) -> AIBuddyWorkspaceFile:
        """
        创建工作区文件清单

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param relative_path: 相对路径
        :param object_key: 对象键
        :param storage_id: 对象存储 ID
        :param size: 文件字节数
        :param sha256: 文件 SHA-256 摘要
        :param mime_type: 媒体类型
        :param state: 文件状态
        :return:
        """
        rows = await self.bulk_create_models(
            db,
            [
                {
                    'user_id': user_id,
                    'workspace_id': workspace_id,
                    'relative_path': relative_path,
                    'object_key': object_key,
                    'storage_id': storage_id,
                    'size': size,
                    'sha256': sha256,
                    'mime_type': mime_type,
                    'state': state,
                }
            ],
            flush=True,
        )
        return rows[0]

    async def update_if_revision(self, db: AsyncSession, pk: int, revision: int, obj: dict) -> int:
        """
        按文件版本条件更新工作区文件清单

        :param db: 数据库会话
        :param pk: 记录 ID
        :param revision: 版本号
        :param obj: 文件更新字段
        :return:
        """
        result = await db.execute(
            sa
            .update(self.model)
            .where(self.model.id == pk, self.model.revision == revision, self.model.deleted == 0)
            .values(**obj)
        )
        return result.rowcount or 0


ai_buddy_workspace_file_dao: CRUDAIBuddyWorkspaceFile = CRUDAIBuddyWorkspaceFile(AIBuddyWorkspaceFile)
