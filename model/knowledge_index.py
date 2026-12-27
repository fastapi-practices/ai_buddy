from datetime import datetime

import sqlalchemy as sa

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key


class AIBuddyKnowledgeIndex(Base):
    """知识库索引版本及后台准备进度"""

    __tablename__ = 'ai_buddy_knowledge_index'
    __table_args__ = (
        sa.UniqueConstraint('knowledge_base_id', 'collection', 'deleted', name='uk_ai_buddy_index_collection'),
        sa.Index(
            'uk_ai_buddy_index_active',
            'knowledge_base_id',
            unique=True,
            postgresql_where=sa.text('active AND deleted = 0'),
        ),
        sa.Index('ix_ai_buddy_index_pending', 'state', 'lease_until'),
        {'comment': '知识库索引版本'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    knowledge_base_id: Mapped[int] = mapped_column(sa.BigInteger, comment='知识库 ID')
    provider_id: Mapped[int | None] = mapped_column(sa.BigInteger, comment='向量供应商 ID')
    model_id: Mapped[str] = mapped_column(sa.String(512), comment='已解析的向量模型')
    revision: Mapped[str] = mapped_column(sa.String(128), comment='远程部署修订号')
    encoder: Mapped[str] = mapped_column(sa.String(64), comment='编码环境摘要')
    chunk_chars: Mapped[int] = mapped_column(comment='切片长度')
    overlap: Mapped[int] = mapped_column(comment='重叠长度')
    collection: Mapped[str] = mapped_column(sa.String(255), comment='物理集合')
    active: Mapped[bool] = mapped_column(default=False, comment='是否已发布')
    state: Mapped[str] = mapped_column(sa.String(16), default='ready', comment='准备状态')
    cursor: Mapped[int | None] = mapped_column(sa.BigInteger, default=None, comment='已处理文档游标')
    processed: Mapped[int] = mapped_column(default=0, comment='已完成文档数')
    chunks: Mapped[int] = mapped_column(default=0, comment='切片数')
    computed: Mapped[int] = mapped_column(default=0, comment='本次新计算切片数')
    lease_until: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), default=None, comment='任务租约截止时间'
    )
    token: Mapped[str | None] = mapped_column(sa.String(32), default=None, comment='任务批次标识')
    details: Mapped[dict] = mapped_column(
        JSONB, default_factory=dict, server_default='{}', comment='冻结的处理方案、用量与任务进度'
    )
