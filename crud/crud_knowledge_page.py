from collections.abc import Sequence
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model import AIBuddyKnowledgePage
from backend.utils.timezone import timezone


class CRUDAIBuddyKnowledgePage(CRUDPlus[AIBuddyKnowledgePage]):
    """知识文档的版本化提取缓存"""

    async def lookup(self, db: AsyncSession, ids: list[int], recipe: str) -> dict[int, AIBuddyKnowledgePage]:
        if not ids:
            return {}
        rows = await self.select_models(db, knowledge_id__in=ids, recipe=recipe, deleted=0, limit=len(ids))
        return {row.knowledge_id: row for row in rows}

    async def save(self, db: AsyncSession, pages: list[dict[str, Any]]) -> Sequence[AIBuddyKnowledgePage]:
        """单批次以文档和提取方案为唯一键更新版本，避免逐个查询"""
        if not pages:
            return []
        stmt = insert(self.model).values([{**page, 'created_time': timezone.now()} for page in pages])
        return (
            await db.scalars(
                stmt
                .on_conflict_do_update(
                    index_elements=['knowledge_id', 'recipe', 'deleted'],
                    set_={
                        **{
                            key: getattr(stmt.excluded, key) for key in ('outline', 'stamp', 'object_key', 'storage_id')
                        },
                        'updated_time': timezone.now(),
                    },
                )
                .returning(self.model)
                .execution_options(populate_existing=True)
            )
        ).all()

    async def discard(self, db: AsyncSession, ids: list[int]) -> None:
        if ids:
            await self.delete_model_by_column(
                db,
                id__in=ids,
                deleted=0,
                allow_multiple=True,
                logical_deletion=True,
                deleted_flag_column='deleted',
                deleted_flag_value=self.model.id,
                deleted_at_column='deleted_time',
                deleted_at_factory=timezone.now,
            )


ai_buddy_knowledge_page_dao = CRUDAIBuddyKnowledgePage(AIBuddyKnowledgePage)
