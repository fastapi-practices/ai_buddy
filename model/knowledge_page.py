import sqlalchemy as sa

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key


class AIBuddyKnowledgePage(Base):
    """文档提取缓存和可溯源的 Wiki 目录"""

    __tablename__ = 'ai_buddy_knowledge_page'
    __table_args__ = (sa.UniqueConstraint('knowledge_id', 'recipe', 'deleted', name='uk_ai_buddy_page_document'),)

    id: Mapped[id_key] = mapped_column(init=False)
    knowledge_id: Mapped[int] = mapped_column(sa.BigInteger, comment='文档 ID')
    knowledge_base_id: Mapped[int] = mapped_column(sa.BigInteger, index=True, comment='知识库 ID')
    recipe: Mapped[str] = mapped_column(sa.String(64), comment='文档提取方案')
    stamp: Mapped[str] = mapped_column(sa.String(64), comment='文档修订标记')
    object_key: Mapped[str | None] = mapped_column(sa.String(512), default=None, comment='重新提取的正文对象键')
    storage_id: Mapped[int | None] = mapped_column(sa.BigInteger, default=None, comment='正文存储 ID')
    outline: Mapped[dict] = mapped_column(JSONB, default_factory=dict, comment='按原文摘录的章节目录及主题')
