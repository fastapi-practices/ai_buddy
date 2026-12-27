from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import ConfigDict, Field

from backend.common.schema import SchemaBase


class AIBuddyKnowledgeStrategyParam(SchemaBase):
    """查询与入库配置分离，价格由管理员提供"""

    model_config = ConfigDict(extra='forbid')

    scenario: Literal['general', 'policy', 'manual', 'finance', 'marketing', 'project'] = Field(
        'general', description='业务场景'
    )
    search: Literal['fast', 'standard', 'precise'] = Field('standard', description='查询方案')
    wiki: bool = Field(False, description='启用自动主题目录')
    reparse: bool = Field(False, description='准备时对存量原件应用当前解析器和 OCR')
    price_per_million: Decimal | None = Field(
        None, ge=0, max_digits=14, decimal_places=6, description='每百万输入单位价格'
    )
    unit: Literal['characters', 'cl100k_base', 'o200k_base'] = Field('characters', description='嵌入模型计价单位')
    price_per_page: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=6, description='每页 OCR 单价')
    currency: Literal['CNY', 'USD'] = Field('CNY', description='计价币种')
    keep_days: int | None = Field(None, ge=1, le=3650, description='自动清理天数，空表示只手动清理')


class GetAIBuddyKnowledgeStrategyDetail(SchemaBase):
    options: AIBuddyKnowledgeStrategyParam = Field(description='当前方案')
    can_reparse: bool = Field(description='可重新解析存量原件')
    reranker_available: bool = Field(description='本地交叉编码器是否就绪')


class AIBuddyKnowledgeWikiQueryParam(SchemaBase):
    topic: str = Field('', max_length=128, description='主题或文件名')
    before_id: int | None = Field(None, description='继续读取的文档游标')
    scope: str | None = Field(None, max_length=256, description='适用条件')
    effective_on: date | None = Field(None, description='适用日期')


class GetAIBuddyKnowledgeWikiPageDetail(SchemaBase):
    knowledge_id: int = Field(description='来源文档 ID')
    title: str = Field(description='文件名')
    topic: str = Field(description='主题')
    summary: str = Field(description='原文摘录')
    headings: list[str] = Field(description='章节目录')
    related: list[int] = Field(description='同页可见的关联文档')
    status: str = Field(description='发布状态')
    scope: str | None = Field(description='适用条件')
