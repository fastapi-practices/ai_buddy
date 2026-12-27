import sqlalchemy as sa

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key


class AIBuddyKnowledgeStrategy(Base):
    """知识库检索与升级策略"""

    __tablename__ = 'ai_buddy_knowledge_strategy'
    __table_args__ = (sa.UniqueConstraint('knowledge_base_id', 'deleted', name='uk_ai_buddy_strategy_base'),)

    id: Mapped[id_key] = mapped_column(init=False)
    knowledge_base_id: Mapped[int] = mapped_column(sa.BigInteger, comment='知识库 ID')
    options: Mapped[dict] = mapped_column(JSONB, default_factory=dict, comment='检索、计价与保留设置')
    cleanup_after: Mapped[float | None] = mapped_column(default=None, index=True, comment='下次版本清理时间戳')
