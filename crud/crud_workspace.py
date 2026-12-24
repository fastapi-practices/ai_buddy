import sqlalchemy as sa

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import created_model
from backend.plugin.ai_buddy.model.workspace import AIBuddyWorkspace


class CRUDAIBuddyWorkspace(CRUDPlus[AIBuddyWorkspace]):
    """AI 交付工作区数据库操作类"""

    async def get(
        self, db: AsyncSession, user_id: int, workspace_id: str, *, for_update: bool = False
    ) -> AIBuddyWorkspace | None:
        """
        获取当前用户工作区

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param for_update: 是否锁定记录
        :return:
        """
        statement = sa.select(self.model).where(
            self.model.user_id == user_id, self.model.workspace_id == workspace_id, self.model.deleted == 0
        )
        if for_update:
            statement = statement.with_for_update()
        return await db.scalar(statement)

    async def create(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        workspace_id: str,
        name: str,
        backend: str,
        object_prefix: str,
    ) -> AIBuddyWorkspace:
        """
        创建工作区

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param workspace_id: 工作区 ID
        :param name: 工作区名称
        :param backend: 工作区后端
        :param object_prefix: 对象前缀
        :return:
        """
        rows = await self.bulk_create_models(
            db,
            [
                {
                    'user_id': user_id,
                    'workspace_id': workspace_id,
                    'name': name,
                    'backend': backend,
                    'object_prefix': object_prefix,
                }
            ],
            flush=True,
        )
        return created_model(rows)


ai_buddy_workspace_dao: CRUDAIBuddyWorkspace = CRUDAIBuddyWorkspace(AIBuddyWorkspace)
