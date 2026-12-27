from datetime import date

import sqlalchemy as sa

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key


class AIBuddyKnowledgePublication(Base):
    """知识文档适用范围，独立于索引版本和文件访问授权"""

    __tablename__ = 'ai_buddy_knowledge_publication'
    __table_args__ = (
        sa.UniqueConstraint('knowledge_id', 'deleted', name='uk_ai_buddy_publication_document'),
        {'comment': '知识文档适用范围'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    knowledge_id: Mapped[int] = mapped_column(sa.BigInteger, comment='文档 ID')
    knowledge_base_id: Mapped[int] = mapped_column(sa.BigInteger, index=True, comment='知识库 ID')
    status: Mapped[str] = mapped_column(sa.String(16), comment='发布状态')
    conditions: Mapped[dict[str, str]] = mapped_column(JSONB, default_factory=dict, comment='结构化适用条件')
    scope: Mapped[str | None] = mapped_column(sa.String(256), default=None, comment='适用主体、地区或软件版本')
    effective_from: Mapped[date | None] = mapped_column(default=None, comment='生效日期')
    effective_until: Mapped[date | None] = mapped_column(default=None, comment='有效期末日（含）')
