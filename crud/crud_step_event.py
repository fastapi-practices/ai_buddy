from collections.abc import Collection, Sequence
from itertools import batched

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.step_event import AIBuddyStepEvent


class CRUDAIBuddyStepEvent(CRUDPlus[AIBuddyStepEvent]):
    """AI 步骤事件数据库操作类"""

    async def get_all(self, db: AsyncSession, run_id: str) -> Sequence[AIBuddyStepEvent]:
        """
        按写入顺序获取运行事件

        :param db: 数据库会话
        :param run_id: 运行 ID
        :return:
        """
        stmt = select(self.model).where(self.model.run_id == run_id).order_by(self.model.id.asc())
        return (await db.execute(stmt)).scalars().all()

    async def create(self, db: AsyncSession, obj: AIBuddyStepEvent) -> None:
        """
        追加事件，仅忽略同一运行内的重复幂等键

        :param db: 数据库会话
        :param obj: 步骤事件记录
        :return:
        """
        stmt = (
            insert(self.model)
            .values(**orm_values(obj))
            .on_conflict_do_nothing(index_elements=[self.model.run_id, self.model.idempotency_key])
        )
        await db.execute(stmt)

    async def delete_by_run_ids(self, db: AsyncSession, run_ids: Collection[str]) -> int:
        """
        物理删除指定运行的记录

        :param db: 数据库会话
        :param run_ids: 运行 ID 集合
        :return:
        """
        count = 0
        for batch in batched(run_ids, 500):
            count += await self.delete_model_by_column(db, run_id__in=list(batch), allow_multiple=True)
        return count


ai_buddy_step_event_dao: CRUDAIBuddyStepEvent = CRUDAIBuddyStepEvent(AIBuddyStepEvent)
