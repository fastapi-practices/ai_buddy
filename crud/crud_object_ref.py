from collections.abc import Sequence

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.object_ref import AIBuddyObjectRef


class CRUDAIBuddyObjectRef(CRUDPlus[AIBuddyObjectRef]):
    """AI 统一对象引用数据库操作类"""

    async def get_counts(self, db: AsyncSession, object_ids: Sequence[int]) -> dict[int, int]:
        """按对象分组统计当前批次的有效引用数"""
        if not object_ids:
            return {}
        stmt = (
            select(self.model.object_id, func.count())
            .where(self.model.object_id.in_(object_ids), self.model.deleted == 0)
            .group_by(self.model.object_id)
        )
        return dict((await db.execute(stmt)).tuples().all())

    async def add_by_owner(self, db: AsyncSession, *, owners: dict[int, tuple[str, str]]) -> set[int]:
        """按引用唯一约束去重，仅返回本次实际新增引用的对象 ID"""
        if not owners:
            return set()
        stmt = (
            insert(self.model)
            .on_conflict_do_nothing(constraint='uk_ai_buddy_object_ref_owner')
            .returning(self.model.object_id)
        )
        rows = [
            orm_values(AIBuddyObjectRef(object_id=pk, owner_type=owner_type, owner_id=owner_id))
            for pk, (owner_type, owner_id) in owners.items()
        ]
        return set(await db.scalars(stmt, rows))

    async def delete_by_owner(self, db: AsyncSession, *, owners: dict[int, tuple[str, str]]) -> set[int]:
        """删除指定引用方的当前批次引用，返回实际移除的对象 ID 用于审计"""
        if not owners:
            return set()
        stmt = (
            delete(self.model)
            .where(
                tuple_(self.model.object_id, self.model.owner_type, self.model.owner_id).in_([
                    (pk, kind, value) for pk, (kind, value) in owners.items()
                ]),
                self.model.deleted == 0,
            )
            .returning(self.model.object_id)
        )
        return set(await db.scalars(stmt))


ai_buddy_object_ref_dao: CRUDAIBuddyObjectRef = CRUDAIBuddyObjectRef(AIBuddyObjectRef)
