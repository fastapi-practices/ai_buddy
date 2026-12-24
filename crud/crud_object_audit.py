from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.object_audit import AIBuddyObjectAudit


class CRUDAIBuddyObjectAudit(CRUDPlus[AIBuddyObjectAudit]):
    """AI 统一对象审计数据库操作类"""

    async def get_all(self, db: AsyncSession, object_id: int) -> Sequence[AIBuddyObjectAudit]:
        """
        按时间顺序获取对象审计记录

        :param db: 数据库会话
        :param object_id: 对象 ID
        :return:
        """
        return await self.select_models_order(db, 'id', 'asc', object_id=object_id, deleted=0)

    async def create(self, db: AsyncSession, obj: AIBuddyObjectAudit) -> None:
        """
        追加审计记录

        :param db: 数据库会话
        :param obj: 审计记录
        :return:
        """
        await self.bulk_create_models(db, [orm_values(obj)], flush=True)

    async def bulk_create(self, db: AsyncSession, rows: Sequence[AIBuddyObjectAudit]) -> None:
        """批量追加对象状态与引用审计"""
        if rows:
            # 可空列交替出现时 SQLAlchemy 会拆成单条插入，先按列组合归并
            ordered = sorted(rows, key=lambda row: (row.detail is None, row.actor_id is None))
            await self.bulk_create_models(db, [orm_values(row) for row in ordered], flush=True)


ai_buddy_object_audit_dao: CRUDAIBuddyObjectAudit = CRUDAIBuddyObjectAudit(AIBuddyObjectAudit)
