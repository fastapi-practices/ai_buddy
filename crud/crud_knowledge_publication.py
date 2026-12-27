from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model.knowledge_publication import AIBuddyKnowledgePublication
from backend.utils.timezone import timezone


class CRUDAIBuddyKnowledgePublication(CRUDPlus[AIBuddyKnowledgePublication]):
    """文档发布条件数据库操作类"""

    async def delete(self, db: AsyncSession, pks: Sequence[int]) -> None:
        if pks:
            await self.delete_model_by_column(
                db,
                allow_multiple=True,
                logical_deletion=True,
                deleted_flag_column='deleted',
                deleted_flag_value=self.model.id,
                deleted_at_column='deleted_time',
                deleted_at_factory=timezone.now(),
                knowledge_id__in=pks,
                deleted=0,
            )


ai_buddy_publication_dao = CRUDAIBuddyKnowledgePublication(AIBuddyKnowledgePublication)
