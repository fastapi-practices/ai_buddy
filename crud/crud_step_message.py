from collections.abc import Collection, Sequence
from itertools import batched

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.model.step_message import AIBuddyStepMessage
from backend.utils.timezone import timezone


class CRUDAIBuddyStepMessage(CRUDPlus[AIBuddyStepMessage]):
    """AI 步骤消息内容数据库操作类"""

    async def get_by_sha256s(self, db: AsyncSession, sha256s: Collection[str]) -> Sequence[AIBuddyStepMessage]:
        """
        通过摘要批量获取消息内容

        :param db: 数据库会话
        :param sha256s: 消息摘要集合
        :return:
        """
        messages = []
        for batch in batched(sha256s, 200):
            messages.extend(await self.select_models(db, sha256__in=batch))
        return messages

    async def create_missing(self, db: AsyncSession, contents: dict[str, str]) -> None:
        """
        分批只查询已有摘要，插入缺失的消息内容时由唯一约束处理并发写入

        :param db: 数据库会话
        :param contents: 按摘要去重的消息内容
        :return:
        """
        created_time = timezone.now()
        for batch in batched(sorted(contents), 200):
            existing = set(await db.scalars(select(self.model.sha256).where(self.model.sha256.in_(batch))))
            rows = [
                {'sha256': digest, 'content': contents[digest], 'created_time': created_time}
                for digest in batch
                if digest not in existing
            ]
            if rows:
                stmt = insert(self.model).on_conflict_do_nothing(index_elements=[self.model.sha256])
                await db.execute(stmt, rows)


ai_buddy_step_message_dao: CRUDAIBuddyStepMessage = CRUDAIBuddyStepMessage(AIBuddyStepMessage)
