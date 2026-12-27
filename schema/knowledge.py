from datetime import date, datetime
from typing import Literal, Self

from pydantic import ConfigDict, Field, model_validator

from backend.common.schema import SchemaBase
from backend.plugin.ai_buddy.enums import AIBuddyKnowledgeFileType


class AIBuddyKnowledgeDocumentAllQueryParam(SchemaBase):
    """AI 知识文档全集查询参数"""

    include_content: bool = Field(True, description='是否返回知识正文')


class AIBuddyKnowledgeDocumentQueryParam(SchemaBase):
    """AI 知识文档查询参数"""

    title: str | None = Field(None, description='知识标题')
    include_content: bool = Field(True, description='是否返回知识正文')


class AIBuddyKnowledgeSchemaBase(SchemaBase):
    """AI 知识文档基础模型"""

    title: str = Field(description='知识标题')
    source: str | None = Field(None, description='知识来源')


class CreateAIBuddyKnowledgeParam(AIBuddyKnowledgeSchemaBase):
    """创建 AI 知识文档参数"""

    knowledge_base_id: int = Field(description='知识库 ID')
    file_type: AIBuddyKnowledgeFileType = Field(
        AIBuddyKnowledgeFileType.txt, description='文档类型：md、txt、pdf、docx、pptx、xlsx、image'
    )
    provider_id: int | None = Field(None, description='向量化供应商 ID，空则使用知识库配置')
    model_id: str | None = Field(None, description='向量化模型 ID，空则使用知识库配置')


class GetAIBuddyKnowledgeDetail(AIBuddyKnowledgeSchemaBase):
    """AI 知识文档详情"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description='知识文档 ID')
    user_id: int = Field(description='用户 ID')
    knowledge_base_id: int = Field(description='知识库 ID')
    file_type: AIBuddyKnowledgeFileType = Field(description='文档类型：md、txt、pdf、docx、pptx、xlsx、image')
    content: str = Field(description='知识抽取正文')
    object_key: str | None = Field(None, description='抽取正文 S3 对象键')
    source_object_key: str | None = Field(None, description='原始文件 S3 对象键')
    source_storage_id: int | None = Field(None, description='原始文件对象存储 ID')
    source_mime_type: str | None = Field(None, description='原始文件媒体类型')
    source_size: int | None = Field(None, description='原始文件字节数')
    provider_id: int | None = Field(None, description='向量化供应商 ID')
    model_id: str | None = Field(None, description='向量化模型 ID')
    created_time: datetime = Field(description='创建时间')
    updated_time: datetime | None = Field(None, description='更新时间')


class AIBuddyKnowledgePublicationParam(SchemaBase):
    """维护检索可用性，不改变原件权限"""

    model_config = ConfigDict(from_attributes=True)

    status: Literal['reference', 'published', 'draft', 'withdrawn'] = Field('reference', description='文件状态')
    scope: str | None = Field(None, max_length=256, description='适用范围')
    effective_from: date | None = Field(None, description='生效日')
    effective_until: date | None = Field(None, description='末日（含）')

    @model_validator(mode='after')
    def validate_dates(self) -> Self:
        if self.effective_from and self.effective_until and self.effective_from > self.effective_until:
            raise ValueError('有效期末日不能早于生效日')
        return self


class GetAIBuddyKnowledgePublicationDetail(AIBuddyKnowledgePublicationParam):
    """知识文档问答适用条件详情"""


class AIBuddyKnowledgeScope(SchemaBase):
    """查询中的适用日期和已知业务条件，与权限独立"""

    on: date = Field(description='制度适用日期')
    conditions: dict[str, str] = Field(default_factory=dict, max_length=8, description='明确的适用条件')
