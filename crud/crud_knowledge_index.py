from collections.abc import Sequence

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model.knowledge_base import AIBuddyKnowledgeBase
from backend.plugin.ai_buddy.model.knowledge_index import AIBuddyKnowledgeIndex
from backend.utils.timezone import timezone


class CRUDAIBuddyKnowledgeIndex(CRUDPlus[AIBuddyKnowledgeIndex]):
    """知识库索引数据库操作类"""

    @staticmethod
    async def add(db: AsyncSession, version: AIBuddyKnowledgeIndex) -> None:
        """登记已经解析并冻结的模型和切片方案"""
        db.add(version)
        await db.flush()

    async def get_versions(self, db: AsyncSession, base_id: int) -> Sequence[AIBuddyKnowledgeIndex]:
        """按库读取受版本保留上限约束的历史"""
        return await self.select_models_order(db, 'id', 'desc', knowledge_base_id=base_id, deleted=0, limit=32)

    async def get_active(self, db: AsyncSession, base_id: int) -> AIBuddyKnowledgeIndex | None:
        return await self.select_model_by_column(db, knowledge_base_id=base_id, active=True, deleted=0)

    async def lock_retry_base(self, db: AsyncSession) -> int | None:
        """在知识库锁下选择一个到期的在用版本，跳过正在修改或切换的库"""
        due = self.model.details['retry_after'].as_float()
        stmt = (
            select(AIBuddyKnowledgeBase.id)
            .join(self.model, self.model.knowledge_base_id == AIBuddyKnowledgeBase.id)
            .where(
                AIBuddyKnowledgeBase.deleted == 0,
                self.model.deleted == 0,
                self.model.active.is_(True),
                self.model.state.in_(('stale', 'failed')),
                due <= timezone.now().timestamp(),
            )
            .order_by(due, self.model.id)
            .limit(1)
            .with_for_update(of=AIBuddyKnowledgeBase, skip_locked=True)
        )
        return await db.scalar(stmt)

    async def lock_pending(self, db: AsyncSession) -> AIBuddyKnowledgeIndex | None:
        """用跳过锁定行的方式领取一个待处理或租约过期的批次"""
        stmt = (
            select(self.model)
            .where(
                self.model.deleted == 0,
                self.model.state.in_(('queued', 'building')),
                or_(self.model.lease_until.is_(None), self.model.lease_until < timezone.now()),
            )
            .order_by(self.model.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return await db.scalar(stmt)

    async def lock_batch(self, db: AsyncSession, pk: int, token: str) -> AIBuddyKnowledgeIndex | None:
        """通过行锁与租约标识排除过期、取消及已重新领取的任务"""
        return await db.scalar(
            select(self.model)
            .where(
                self.model.id == pk, self.model.deleted == 0, self.model.token == token, self.model.state == 'building'
            )
            .with_for_update()
        )

    async def invalidate(self, db: AsyncSession, base_id: int, *, removed: bool = False) -> None:
        """文档变动使历史覆盖记录失效，撤销进行中的批次租约"""
        await self.update_model_by_column(
            db,
            {
                'state': case((self.model.details['job'].astext.in_(('prepare', 'repair')), 'queued'), else_='stale'),
                'cursor': None,
                'token': None,
                'lease_until': None,
                'processed': 0,
                'chunks': 0,
                'computed': 0,
            },
            knowledge_base_id=base_id,
            deleted=0,
            state__in=['queued', 'building'],
            allow_multiple=True,
        )
        filters = {} if removed else {'active': False}
        await self.update_model_by_column(
            db,
            {'state': 'stale'},
            knowledge_base_id=base_id,
            deleted=0,
            state__in=['ready', 'estimated'],
            allow_multiple=True,
            **filters,
        )

    async def delete(self, db: AsyncSession, base_id: int, pk: int | None = None) -> int:
        filters = {'id': pk} if pk is not None else {}
        return await self.delete_model_by_column(
            db,
            logical_deletion=True,
            deleted_flag_column='deleted',
            deleted_flag_value=self.model.id,
            deleted_at_column='deleted_time',
            deleted_at_factory=timezone.now(),
            knowledge_base_id=base_id,
            deleted=0,
            allow_multiple=True,
            **filters,
        )


ai_buddy_knowledge_index_dao = CRUDAIBuddyKnowledgeIndex(AIBuddyKnowledgeIndex)
