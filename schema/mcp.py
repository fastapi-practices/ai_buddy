from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, HttpUrl, field_serializer

from backend.common.schema import SchemaBase
from backend.plugin.ai_buddy.enums import AIBuddyMcpType, AIBuddyToolPolicy
from backend.plugin.ai_buddy.security.ssrf import mcp_internal_address
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID
from backend.plugin.ai_buddy.utils.sensitive_data import mask_sensitive_data


class AIBuddyMcpQueryParam(SchemaBase):
    """AI MCP 查询参数"""

    name: str | None = Field(None, description='MCP 名称')
    type: int | None = Field(None, description='MCP 类型')


class AIBuddyMcpSchemaBase(SchemaBase):
    """AI MCP 基础模型"""

    name: str = Field(description='MCP 名称')
    type: Literal[AIBuddyMcpType.sse, AIBuddyMcpType.streamable_http] = Field(
        AIBuddyMcpType.streamable_http, description='MCP 类型'
    )
    enabled: bool = Field(True, description='是否启用 MCP')
    sort: int = Field(0, ge=0, le=2147483647, description='排序')
    category: str | None = Field(None, max_length=32, description='分类')
    icon: str | None = Field(None, max_length=16, description='图标字符')
    tool_policies: dict[Annotated[str, Field(min_length=1, max_length=256)], AIBuddyToolPolicy] | None = Field(
        None, max_length=500, description='工具策略，* 匹配未单独设置的工具'
    )
    description: str | None = Field(None, description='MCP 描述')
    url: HttpUrl | None = Field(None, description='MCP 端点链接')
    headers: dict[str, Any] | None = Field(None, description='请求 MCP 端点时的请求头')
    timeout: float = Field(5, gt=0, le=600, description='客户端初始化超时时间（秒）')
    read_timeout: float = Field(5 * 60, gt=0, le=3600, description='等待新消息的最长时间（秒）')
    tool_prefix: str | None = Field(None, description='MCP 工具名称前缀')
    include_instructions: bool = Field(False, description='是否注入 MCP 服务说明')

    @field_serializer('url')
    @staticmethod
    def serialize_url(url: HttpUrl | None) -> str | None:
        """
        序列化 MCP 端点链接

        :param url: 请求地址
        :return:
        """
        return str(url) if url else None


class CreateAIBuddyMcpParam(AIBuddyMcpSchemaBase):
    """创建 AI MCP 参数"""


class UpdateAIBuddyMcpParam(AIBuddyMcpSchemaBase):
    """更新 AI MCP 参数"""


class ImportAIBuddyMcpParam(SchemaBase):
    """导入 MCP JSON 参数"""

    config: str = Field(description='Claude Desktop / Cursor mcpServers JSON')


class ImportAIBuddyMcpResult(SchemaBase):
    """导入 MCP 结果"""

    created: int = Field(description='新建条数')
    skipped: list[str] = Field(default_factory=list, description='因重名跳过的名称')


class GetAIBuddyMcpDetail(AIBuddyMcpSchemaBase):
    """AI MCP 详情"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description='MCP ID')
    user_id: int = Field(description='用户 ID')
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')
    can_clone: bool = Field(False, description='是否允许复制为个人配置')

    def model_post_init(self, context: Any, /) -> None:
        """内置 MCP 默认只返回使用信息，管理端显式请求配置时才保留请求头"""
        if self.user_id != SYSTEM_OWNER_USER_ID:
            return
        admin = bool(context and context.get('is_superuser'))
        restricted = bool(
            self.url
            and (mcp_internal_address(str(self.url)) or self.url.query or self.url.username or self.url.password)
        )
        self.can_clone = not self.tool_policies and not restricted
        if not admin:
            self.headers = None
            self.tool_policies = None
            if self.url and restricted:
                parsed = urlsplit(str(self.url))
                self.url = HttpUrl(f'{parsed.scheme}://{parsed.netloc.rsplit("@", 1)[-1]}/')

    @field_serializer('headers')
    @staticmethod
    def serialize_sensitive_data(value: dict[str, Any] | None) -> dict[str, Any] | None:
        """
        脱敏序列化 MCP 敏感配置

        :param value: 待处理值
        :return:
        """
        return mask_sensitive_data(value)


class GetAIBuddyMcpToolDetail(SchemaBase):
    """MCP 可用工具与当日调用统计"""

    name: str
    description: str | None
    read_only: bool
    policy: AIBuddyToolPolicy
    calls: int | None = None
    errors: int | None = None
    average_ms: int | None = None


class GetAIBuddyMcpEntryDetail(SchemaBase):
    """MCP 提示词或文本资源"""

    name: str
    description: str | None
    uri: str | None = None
    arguments: dict[str, bool] = Field(default_factory=dict, description='参数名及是否必填')


class GetAIBuddyMcpCatalogDetail(SchemaBase):
    """MCP 实时能力清单"""

    elapsed_ms: int
    tools: list[GetAIBuddyMcpToolDetail]
    prompts: list[GetAIBuddyMcpEntryDetail]
    resources: list[GetAIBuddyMcpEntryDetail]


class ReadAIBuddyMcpEntryParam(SchemaBase):
    """只读取服务明确列出的资源或提示词"""

    kind: Literal['prompt', 'resource']
    key: str = Field(min_length=1, max_length=2048)
    arguments: dict[str, Annotated[str, Field(max_length=4096)]] = Field(default_factory=dict, max_length=64)


class UpdateAIBuddyMcpToolsParam(SchemaBase):
    """更新内置 MCP 工具权限"""

    tool_policies: dict[Annotated[str, Field(min_length=1, max_length=256)], AIBuddyToolPolicy] = Field(max_length=500)
