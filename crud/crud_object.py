from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.enums import AIBuddyObjectState
from backend.plugin.ai_buddy.model.object import AIBuddyObject
from backend.plugin.ai_buddy.model.object_ref import AIBuddyObjectRef


class CRUDAIBuddyObject(CRUDPlus[AIBuddyObject]):
    """AI 统一对象数据库操作类"""

    async def get_owned(self, db: AsyncSession, pk: int, user_id: int) -> AIBuddyObject | None:
        """
        获取当前用户的对象

        :param db: 数据库会话
        :param pk: 对象 ID
        :param user_id: 用户 ID
        :return:
        """
        return await self.select_model_by_column(db, id=pk, user_id=user_id, deleted=0)

    async def get_for_update(self, db: AsyncSession, pk: int) -> AIBuddyObject | None:
        """
        锁定并获取对象，引用计数与状态的读改写必须串行

        :param db: 数据库会话
        :param pk: 对象 ID
        :return:
        """
        stmt = (await self.select(id=pk, deleted=0)).with_for_update()
        return (await db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()

    async def get_by_owner_for_update(
        self, db: AsyncSession, *, owner_type: str, owner_id: str, limit: int
    ) -> Sequence[AIBuddyObject]:
        """关联引用表，按对象 ID 顺序锁定本批待释放的对象"""
        stmt = (
            (await self.select(deleted=0))
            .join(AIBuddyObjectRef, AIBuddyObjectRef.object_id == self.model.id)
            .where(
                AIBuddyObjectRef.deleted == 0,
                AIBuddyObjectRef.owner_type == owner_type,
                AIBuddyObjectRef.owner_id == owner_id,
            )
            .order_by(self.model.id)
            .limit(limit)
            .with_for_update(of=self.model)
            .execution_options(populate_existing=True)
        )
        return (await db.scalars(stmt)).all()

    async def get_by_keys_for_update(
        self, db: AsyncSession, *, location: str, keys: Sequence[tuple[int, str]], user_id: int
    ) -> Sequence[AIBuddyObject]:
        """以存储 ID 和对象键联合匹配，按固定顺序锁定当前用户的对象"""
        if not keys:
            return []
        stmt = (
            (await self.select(location=location, user_id=user_id, deleted=0))
            .where(tuple_(self.model.storage_id, self.model.object_key).in_(keys))
            .order_by(self.model.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await db.scalars(stmt)).all()

    async def get_garbage_candidates(
        self, db: AsyncSession, *, now: datetime, user_id: int | None, limit: int
    ) -> Sequence[AIBuddyObject]:
        """
        获取宽限期已过且无引用的墓碑对象

        :param db: 数据库会话
        :param now: 当前时间
        :param user_id: 用户 ID，为空时扫描全部用户
        :param limit: 返回条数
        :return:
        """
        stmt = select(self.model).where(
            self.model.deleted == 0,
            self.model.state == AIBuddyObjectState.tombstoned.value,
            self.model.ref_count == 0,
            self.model.delete_after_time <= now,
        )
        if user_id is not None:
            stmt = stmt.where(self.model.user_id == user_id)
        stmt = stmt.order_by(self.model.id.asc()).limit(limit).with_for_update(skip_locked=True)
        return (await db.execute(stmt)).scalars().all()

    async def insert_missing(self, db: AsyncSession, objects: Sequence[AIBuddyObject]) -> set[int]:
        """按存储位置和对象键去重，返回本次新登记的对象 ID"""
        if not objects:
            return set()
        stmt = (
            insert(self.model)
            .on_conflict_do_nothing(constraint='uk_ai_buddy_object_location_key')
            .returning(self.model.id)
        )
        rows = [orm_values(obj) for obj in objects]
        return set(await db.scalars(stmt, rows, execution_options={'render_nulls': True}))


ai_buddy_object_dao: CRUDAIBuddyObject = CRUDAIBuddyObject(AIBuddyObject)
