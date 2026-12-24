from collections.abc import Collection
from itertools import batched

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.step_snapshot import AIBuddyStepSnapshot
from backend.plugin.ai_buddy.model.step_tool_effect import AIBuddyStepToolEffect


class CRUDAIBuddyStepSnapshot(CRUDPlus[AIBuddyStepSnapshot]):
    """AI 步骤快照数据库操作类"""

    async def get_latest(
        self, db: AsyncSession, run_id: str, *, include_interrupted: bool
    ) -> AIBuddyStepSnapshot | None:
        """
        获取运行最新快照，默认只返回已结算的快照

        :param db: 数据库会话
        :param run_id: 运行 ID
        :param include_interrupted: 是否包含中断快照
        :return:
        """
        stmt = select(self.model).where(self.model.run_id == run_id)
        if not include_interrupted:
            stmt = stmt.where(self.model.state == 'complete')
        return (await db.execute(stmt.order_by(self.model.id.desc()).limit(1))).scalar_one_or_none()

    async def get_recovery_snapshots(
        self, db: AsyncSession, run_ids: Collection[str]
    ) -> dict[str, AIBuddyStepSnapshot]:
        """
        按运行取最新快照，包含中断快照，排除仍有工具副作用未结算的运行

        :param db: 数据库会话
        :param run_ids: 本批最新运行 ID
        :return:
        """
        if not run_ids:
            return {}
        latest = select(func.max(self.model.id)).where(self.model.run_id.in_(run_ids)).group_by(self.model.run_id)
        unresolved = select(AIBuddyStepToolEffect.id).where(
            AIBuddyStepToolEffect.run_id == self.model.run_id,
            AIBuddyStepToolEffect.status == 'started',
        )
        stmt = select(self.model).where(self.model.id.in_(latest), ~unresolved.exists())
        return {row.run_id: row for row in await db.scalars(stmt)}

    async def get_list_by_run_id(self, db: AsyncSession, run_id: str) -> list[AIBuddyStepSnapshot]:
        """
        按写入顺序获取运行的已结算快照

        :param db: 数据库会话
        :param run_id: 运行 ID
        :return:
        """
        stmt = select(self.model).where(self.model.run_id == run_id, self.model.state == 'complete')
        return list((await db.execute(stmt.order_by(self.model.id.asc()))).scalars())

    async def create(self, db: AsyncSession, obj: AIBuddyStepSnapshot) -> bool:
        """
        保存快照，仅忽略同一运行内的重复幂等键

        :param db: 数据库会话
        :param obj: 快照
        :return:
        """
        stmt = (
            insert(self.model)
            .values(**orm_values(obj))
            .on_conflict_do_nothing(index_elements=[self.model.run_id, self.model.idempotency_key])
        )
        return await db.scalar(stmt.returning(self.model.id)) is not None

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


ai_buddy_step_snapshot_dao: CRUDAIBuddyStepSnapshot = CRUDAIBuddyStepSnapshot(AIBuddyStepSnapshot)
