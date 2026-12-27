from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model import AIBuddyKnowledgeStrategy
from backend.utils.timezone import timezone


class CRUDAIBuddyKnowledgeStrategy(CRUDPlus[AIBuddyKnowledgeStrategy]):
    """按知识库保存检索策略"""

    async def get(self, db: AsyncSession, pk: int) -> AIBuddyKnowledgeStrategy | None:
        return await self.select_model_by_column(db, knowledge_base_id=pk, deleted=0)

    async def save(self, db: AsyncSession, pk: int, options: dict[str, Any], cleanup: float | None) -> None:
        """行锁下以 PostgreSQL 冲突更新保存单库配置"""
        stmt = insert(self.model).values(
            knowledge_base_id=pk, options=options, cleanup_after=cleanup, created_time=timezone.now()
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=['knowledge_base_id', 'deleted'],
                set_={'options': options, 'cleanup_after': cleanup, 'updated_time': timezone.now()},
            )
        )

    async def claim_cleanup(self, db: AsyncSession, now: float) -> AIBuddyKnowledgeStrategy | None:
        """领取一个到期的库，避免多个工作进程竞争"""
        return await db.scalar(
            select(self.model)
            .where(self.model.deleted == 0, self.model.cleanup_after <= now)
            .order_by(self.model.cleanup_after, self.model.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    async def delete(self, db: AsyncSession, pk: int) -> None:
        await self.delete_model_by_column(
            db,
            knowledge_base_id=pk,
            deleted=0,
            logical_deletion=True,
            deleted_flag_column='deleted',
            deleted_flag_value=self.model.id,
            deleted_at_column='deleted_time',
            deleted_at_factory=timezone.now,
        )


ai_buddy_knowledge_strategy_dao = CRUDAIBuddyKnowledgeStrategy(AIBuddyKnowledgeStrategy)
