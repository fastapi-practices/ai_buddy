from collections.abc import Sequence
from datetime import datetime
from itertools import batched

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.enums import AIBuddyApprovalStatus
from backend.plugin.ai_buddy.model.approval_audit import AIBuddyApprovalAudit


class CRUDAIBuddyApprovalAudit(CRUDPlus[AIBuddyApprovalAudit]):
    """AI 工具审批审计数据库操作类"""

    async def get_by_request_id(self, db: AsyncSession, user_id: int, request_id: str) -> AIBuddyApprovalAudit | None:
        """
        查询当前用户的请求记录

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param request_id: 请求 ID
        :return:
        """
        return await self.select_model_by_column(db, user_id=user_id, request_id=request_id, deleted=0)

    async def get_all(
        self, db: AsyncSession, user_id: int, *, before: int | None = None, limit: int = 100
    ) -> Sequence[AIBuddyApprovalAudit]:
        """
        按用户读取最近审批记录

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param before: 上一页最小 ID
        :param limit: 返回条数
        :return:
        """
        stmt = await self.select(user_id=user_id, deleted=0)
        if before is not None:
            stmt = stmt.where(self.model.id < before)
        return (await db.execute(stmt.order_by(self.model.id.desc()).limit(limit))).scalars().all()

    async def create(self, db: AsyncSession, obj: AIBuddyApprovalAudit) -> None:
        """
        保存审批请求

        :param db: 数据库会话
        :param obj: 审计记录
        :return:
        """
        await self.bulk_create_models(db, [orm_values(obj)], flush=True)

    async def resolve(
        self,
        db: AsyncSession,
        user_id: int,
        request_ids: Sequence[str],
        status: AIBuddyApprovalStatus,
        resolved_time: datetime,
    ) -> None:
        """
        结束待处理记录，保留首次已确认的用户决定

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param request_ids: 审批请求 ID 列表
        :param status: 结束状态
        :param resolved_time: 结束时间
        :return:
        """
        statuses = (
            (AIBuddyApprovalStatus.pending, AIBuddyApprovalStatus.cancelled, AIBuddyApprovalStatus.expired)
            if status in (AIBuddyApprovalStatus.approved, AIBuddyApprovalStatus.denied)
            else (AIBuddyApprovalStatus.pending,)
        )
        for batch in batched(request_ids, 200):
            await self.update_model_by_column(
                db,
                {'status': status, 'resolved_time': resolved_time},
                allow_multiple=True,
                user_id=user_id,
                request_id__in=batch,
                status__in=statuses,
                deleted=0,
            )


ai_buddy_approval_audit_dao: CRUDAIBuddyApprovalAudit = CRUDAIBuddyApprovalAudit(AIBuddyApprovalAudit)
