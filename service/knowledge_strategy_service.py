from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.plugin.ai_buddy.crud.crud_knowledge_strategy import ai_buddy_knowledge_strategy_dao
from backend.plugin.ai_buddy.schema.knowledge_strategy import (
    AIBuddyKnowledgeStrategyParam,
    GetAIBuddyKnowledgeStrategyDetail,
)
from backend.plugin.ai_buddy.service.knowledge_service import ai_buddy_knowledge_service
from backend.plugin.ai_buddy.utils.knowledge_rerank import has_reranker
from backend.utils.timezone import timezone


class AIBuddyKnowledgeStrategyService:
    """知识库检索策略和工作量计价"""

    @staticmethod
    async def get(*, db: AsyncSession, pk: int) -> AIBuddyKnowledgeStrategyParam:
        record = await ai_buddy_knowledge_strategy_dao.get(db, pk)
        return AIBuddyKnowledgeStrategyParam.model_validate(record.options if record else {}, extra='ignore')

    async def manage(
        self,
        *,
        db: AsyncSession,
        pk: int,
        user_id: int,
        is_superuser: bool,
        obj: AIBuddyKnowledgeStrategyParam | None = None,
    ) -> GetAIBuddyKnowledgeStrategyDetail:
        await ai_buddy_knowledge_service.get_managed_base(
            db=db, pk=pk, user_id=user_id, is_superuser=is_superuser, lock=obj is not None
        )
        if not obj:
            return GetAIBuddyKnowledgeStrategyDetail(
                options=await self.get(db=db, pk=pk), can_reparse=is_superuser, reranker_available=has_reranker()
            )
        if obj.search == 'precise' and not has_reranker():
            raise errors.RequestError(msg='请先安装本地 BGE 重排模型')
        if obj.reparse and not is_superuser and not (await self.get(db=db, pk=pk)).reparse:
            raise errors.ForbiddenError(msg='重新解析原件需要平台管理员权限')
        await ai_buddy_knowledge_strategy_dao.save(
            db, pk, obj.model_dump(mode='json'), timezone.now().timestamp() if obj.keep_days else None
        )
        return GetAIBuddyKnowledgeStrategyDetail(
            options=obj, can_reparse=is_superuser, reranker_available=has_reranker()
        )

    @staticmethod
    def cost(*, details: dict[str, Any], local: bool) -> dict[str, Any]:
        """使用十进制金额，只在相关价格和用量完整时报告合计"""
        prices = details['pricing']
        units = details.get('units', 0)
        pages = details.get('pages', 0)
        per_million = '0' if local or not units else prices.get('price_per_million')
        per_page = '0' if not pages or details.get('ocr') in ('onnx', 'paddleocr') else prices.get('price_per_page')
        total = None
        if per_million is not None and per_page is not None and not details.get('unpriced'):
            total = str(Decimal(per_million) * units / 1000000 + Decimal(per_page) * pages)
        return {
            'amount': total,
            'currency': prices['currency'],
            'unit': prices['unit'],
            'units': units,
            'pages': pages,
            'unpriced': details.get('unpriced', 0),
        }


ai_buddy_knowledge_strategy_service = AIBuddyKnowledgeStrategyService()
