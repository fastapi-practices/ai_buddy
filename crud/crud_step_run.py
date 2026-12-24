from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.app.admin.model.user import User
from backend.common.enums import StatusType
from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.conversation import AIBuddyConversation
from backend.plugin.ai_buddy.model.step_run import AIBuddyStepRun


class CRUDAIBuddyStepRun(CRUDPlus[AIBuddyStepRun]):
    """AI 步骤运行数据库操作类"""

    async def get_by_run_id(self, db: AsyncSession, run_id: str) -> AIBuddyStepRun | None:
        """
        通过运行 ID 获取运行记录

        :param db: 数据库会话
        :param run_id: 运行 ID
        :return:
        """
        return await self.select_model_by_column(db, run_id=run_id)

    async def get_list(
        self, db: AsyncSession, *, parent_run_id: str | None, conversation_id: str | None
    ) -> Sequence[AIBuddyStepRun]:
        """
        按父运行和对话筛选运行记录，按开始时间升序

        :param db: 数据库会话
        :param parent_run_id: 父运行 ID
        :param conversation_id: 对话 ID
        :return:
        """
        if parent_run_id is None and conversation_id is None:
            return []
        filters: dict[str, Any] = {}
        if parent_run_id is not None:
            filters['parent_run_id'] = parent_run_id
        if conversation_id is not None:
            filters['conversation_id'] = conversation_id
        return await self.select_models_order(db, ['started_time', 'id'], ['asc', 'asc'], **filters)

    async def create(self, db: AsyncSession, obj: AIBuddyStepRun) -> bool:
        """
        创建运行记录，仅忽略相同运行 ID 的重复注册

        :param db: 数据库会话
        :param obj: 运行记录
        :return:
        """
        stmt = insert(self.model).values(**orm_values(obj)).on_conflict_do_nothing(index_elements=[self.model.run_id])
        return await db.scalar(stmt.returning(self.model.id)) is not None

    async def get_run_ids(self, db: AsyncSession, conversation_id: str) -> Sequence[str]:
        """
        获取对话下全部运行 ID

        :param db: 数据库会话
        :param conversation_id: 对话 ID
        :return:
        """
        stmt = select(self.model.run_id).where(self.model.conversation_id == conversation_id)
        return (await db.execute(stmt)).scalars().all()

    async def get_recovery_runs(
        self, db: AsyncSession, *, conversation_ids: set[str], message_ids: set[str], agent_name: str
    ) -> Sequence[tuple[AIBuddyStepRun, int, bool, str]]:
        """
        关联有效对话和启用的用户，按最近一次尝试优先读取本批助手消息的顶层运行

        :param db: 数据库会话
        :param conversation_ids: 本批对话 ID
        :param message_ids: 运行元数据中的助手消息 ID
        :param agent_name: 智能体名称
        :return:
        """
        if not conversation_ids or not message_ids:
            return []
        stmt = (
            select(self.model, User.id, User.is_superuser, AIBuddyConversation.title)
            .join(AIBuddyConversation, self.model.conversation_id == AIBuddyConversation.conversation_id)
            .join(User, AIBuddyConversation.user_id == User.id)
            .where(
                self.model.conversation_id.in_(conversation_ids),
                self.model.run_metadata['assistant_message_id'].as_string().in_(message_ids),
                self.model.agent_name == agent_name,
                self.model.parent_run_id.is_(None),
                AIBuddyConversation.deleted == 0,
                User.deleted == 0,
                User.status == StatusType.enable,
            )
            .order_by(self.model.started_time.desc(), self.model.id.desc())
        )
        return (await db.execute(stmt)).tuples().all()

    async def delete_by_conversation_id(self, db: AsyncSession, conversation_id: str) -> int:
        """
        物理删除对话下的运行记录

        :param db: 数据库会话
        :param conversation_id: 对话 ID
        :return:
        """
        return await self.delete_model_by_column(db, conversation_id=conversation_id, allow_multiple=True)


ai_buddy_step_run_dao: CRUDAIBuddyStepRun = CRUDAIBuddyStepRun(AIBuddyStepRun)
