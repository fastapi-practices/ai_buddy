from typing import Any

import sqlalchemy as sa

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.model import Base, id_key
from backend.plugin.ai_buddy.security.mcp_credentials import McpEncryptedJSON


class AIBuddyMcp(Base):
    """AI MCP 表"""

    __tablename__ = 'ai_buddy_mcp'
    __table_args__ = (
        sa.UniqueConstraint('user_id', 'name', 'deleted', name='uk_ai_buddy_mcp_user_id_name_deleted'),
        {'comment': 'AI MCP 表'},
    )

    id: Mapped[id_key] = mapped_column(init=False)
    user_id: Mapped[int] = mapped_column(sa.BigInteger, index=True, comment='用户 ID')
    name: Mapped[str] = mapped_column(sa.String(64), comment='MCP 名称')
    type: Mapped[int] = mapped_column(default=2, comment='MCP 类型（1sse 2streamable_http）')
    enabled: Mapped[bool] = mapped_column(default=True, server_default=sa.false(), comment='是否启用 MCP')
    sort: Mapped[int] = mapped_column(default=0, server_default='0', comment='排序')
    category: Mapped[str | None] = mapped_column(sa.String(32), default=None, comment='分类')
    icon: Mapped[str | None] = mapped_column(sa.String(16), default=None, comment='图标字符')
    tool_policies: Mapped[dict[str, str] | None] = mapped_column(
        JSONB, default=None, comment='按原始工具名设置调用策略'
    )
    description: Mapped[str | None] = mapped_column(sa.Text, default=None, comment='MCP 描述')
    url: Mapped[str | None] = mapped_column(sa.String(256), default=None, comment='MCP 端点链接')
    headers: Mapped[dict[str, Any] | None] = mapped_column(McpEncryptedJSON, default=None, comment='MCP 请求头')
    timeout: Mapped[float] = mapped_column(default=5, comment='客户端初始化超时时间（秒）')
    read_timeout: Mapped[float] = mapped_column(default=5 * 60, comment='等待新消息的最长时间（秒）')
    tool_prefix: Mapped[str | None] = mapped_column(sa.String(64), default=None, comment='MCP 工具名称前缀')
    include_instructions: Mapped[bool] = mapped_column(default=False, comment='是否注入 MCP 服务说明')
