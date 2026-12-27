from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from backend.common.schema import SchemaBase


class AIBuddyKnowledgeBaseQueryParam(SchemaBase):
    """AI 知识库查询参数"""

    name: str | None = Field(None, description='知识库名称')


class AIBuddyKnowledgeBaseSchemaBase(SchemaBase):
    """AI 知识库基础模型"""

    name: str = Field(description='知识库名称')
    description: str | None = Field(None, description='知识库描述')
    provider_id: int | None = Field(None, description='向量化供应商 ID，本地 ONNX 模型不填')
    model_id: str | None = Field(None, description='向量化模型 ID，本地 ONNX 模型需显式指定')


class CreateAIBuddyKnowledgeBaseParam(AIBuddyKnowledgeBaseSchemaBase):
    """创建 AI 知识库参数"""


class UpdateAIBuddyKnowledgeBaseParam(AIBuddyKnowledgeBaseSchemaBase):
    """更新 AI 知识库参数"""


class GetAIBuddyKnowledgeBaseDetail(AIBuddyKnowledgeBaseSchemaBase):
    """AI 知识库详情"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description='知识库 ID')
    user_id: int = Field(description='用户 ID')
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')


class AIBuddyKnowledgeIndexParam(SchemaBase):
    """管理知识库索引，未指定版本时从保存的方案生成候选"""

    model_config = ConfigDict(extra='forbid')

    action: Literal['estimate', 'prepare', 'pin', 'unpin', 'publish', 'cancel', 'discard'] = Field(
        description='操作类型'
    )
    version_id: int | None = Field(None, description='索引版本 ID')
    revision: str = Field('', max_length=128, description='远程模型部署修订号')
    plan: str | None = Field(None, description='预览时的目标集合，防止方案已经变化')


class GetAIBuddyKnowledgeIndexCostDetail(SchemaBase):
    """可核算的索引费用"""

    amount: str | None = Field(None, description='总费用')
    currency: str = Field(description='币种')
    pages: int = Field(description='识别页数')
    unit: str = Field(description='向量计价单位')
    units: int = Field(description='向量输入用量')
    unpriced: int = Field(description='无法估价的文档数')


class GetAIBuddyKnowledgeIndexProgressDetail(SchemaBase):
    """仅返回后台管理需要的运行信息"""

    cost: GetAIBuddyKnowledgeIndexCostDetail | None = Field(None, description='索引费用')
    deferred: bool = Field(False, description='有待补齐向量的文档')
    error: str | None = Field(None, description='任务错误')
    job: Literal['estimate', 'prepare', 'repair'] | None = Field(None, description='任务类型')
    ocr: str | None = Field(None, description='识别方式')
    pinned: bool = Field(False, description='是否固定保留')
    retry_after: float | None = Field(None, description='下次补齐时间戳')
    scenario: str = Field('general', description='分段策略')

    @field_validator('job', mode='before')
    @classmethod
    def normalize_job(cls, value: str | None) -> str | None:
        return value if value in ('estimate', 'prepare', 'repair') else None


class GetAIBuddyKnowledgeIndexDetail(SchemaBase):
    """索引版本与准备进度"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description='索引版本 ID')
    provider_id: int | None = Field(description='向量供应商 ID')
    model_id: str = Field(description='向量模型')
    revision: str = Field(description='部署修订号')
    chunk_chars: int = Field(description='切片长度')
    overlap: int = Field(description='重叠长度')
    active: bool = Field(description='是否已发布')
    state: str = Field(description='准备状态')
    processed: int = Field(description='已处理文档数')
    chunks: int = Field(description='切片数')
    computed: int = Field(description='本次新计算切片数')
    details: GetAIBuddyKnowledgeIndexProgressDetail = Field(description='工作量、费用与任务进度')

    @field_validator('state', mode='before')
    @classmethod
    def normalize_state(cls, value: str) -> str:
        return value if value in ('queued', 'building', 'estimated', 'ready', 'failed', 'stale') else 'stale'


class GetAIBuddyKnowledgeIndexesDetail(SchemaBase):
    """知识库升级预览和历史版本"""

    documents: int = Field(description='当前文档数')
    matching_version_id: int | None = Field(description='候选方案对应的历史版本')
    temporary_storage: bool = Field(description='是否使用临时内存索引')
    model_id: str | None = Field(description='候选向量模型')
    chunk_chars: int = Field(description='候选切片长度')
    overlap: int = Field(description='候选重叠长度')
    plan: str | None = Field(description='候选方案标识')
    reparse: bool = Field(False, description='候选方案是否重读原件')
    scenario: str = Field('general', description='候选分段策略')
    versions: list[GetAIBuddyKnowledgeIndexDetail] = Field(description='索引版本')


class AIBuddyKnowledgeIndexQueryParam(SchemaBase):
    revision: str = Field('', max_length=128, description='远程部署修订号')
