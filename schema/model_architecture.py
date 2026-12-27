from typing import Any, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from backend.common.schema import SchemaBase
from backend.plugin.ai_buddy.enums import AIBuddyModelKind, AIBuddyModelModality
from backend.plugin.ai_buddy.schema.model import AIBuddyThinkingPolicy


class GetAIBuddyModelArchitectureDetail(SchemaBase):
    """模型目录提供的架构建议"""

    source: str = Field(description='数据来源')
    last_updated: str | None = Field(None, description='数据更新时间')
    kind: AIBuddyModelKind | None = Field(None, description='可用的模型类型建议')
    input_modalities: list[AIBuddyModelModality] | None = Field(None, description='输入模态建议')
    tools: bool | None = Field(None, description='工具能力建议')
    thinking: bool | None = Field(None, description='思考能力建议')
    thinking_policy: AIBuddyThinkingPolicy | None = Field(None, description='已确认可选的思考档位')
    context_window: int | None = Field(None, description='上下文窗口建议')
    max_output_tokens: int | None = Field(None, description='最大输出建议')


class GetAIBuddyModelArchitectureSyncSkippedDetail(SchemaBase):
    """未应用架构同步的模型"""

    id: int = Field(description='模型记录 ID')
    model_id: str = Field(description='模型 ID')
    reason: str = Field(description='未同步原因')


class GetAIBuddyModelArchitectureSyncDetail(SchemaBase):
    """模型能力同步结果"""

    updated_count: int = Field(0, description='已更新的模型数量')
    skipped: list[GetAIBuddyModelArchitectureSyncSkippedDetail] = Field(
        default_factory=list, description='未同步的模型与原因'
    )


class AIBuddyModelArchitecturePreviewParam(SchemaBase):
    """平台模型能力预览范围"""

    model_config = ConfigDict(extra='forbid')

    provider_id: int | None = Field(description='平台供应商 ID，显式传空表示全部平台供应商')


class AIBuddyModelArchitectureSyncParam(SchemaBase):
    """仅提交已预览的模型记录，不接收客户端提供的能力值"""

    model_config = ConfigDict(extra='forbid')

    preview_id: UUID = Field(description='操作者本次预览 ID')
    model_ids: list[int] = Field(min_length=1, max_length=10000, description='选择更新的模型记录 ID')
    confirmed_ids: list[int] = Field(default_factory=list, max_length=10000, description='单独确认的风险项记录 ID')
    candidate_ids: dict[int, str] = Field(
        default_factory=dict, max_length=10000, description='模型记录 ID 对应的已选预览版本'
    )


class GetAIBuddyModelArchitectureChangeDetail(SchemaBase):
    """模型能力变更"""

    field: str = Field(description='能力字段')
    before: Any = Field(description='当前值')
    after: Any = Field(description='目录建议值')
    manual: bool = Field(description='当前值为人工修改或来源未知')


class AIBuddyModelArchitectureComparison(SchemaBase):
    """单条目录记录相对当前配置的差异"""

    model_id: str = Field(description='模型 ID')
    source: str | None = Field(None, description='命中的目录来源')
    status: Literal['update', 'review', 'blocked', 'skipped', 'unchanged'] = Field(description='处理方式')
    changes: list[GetAIBuddyModelArchitectureChangeDetail] = Field(default_factory=list, description='字段差异')
    reasons: list[str] = Field(default_factory=list, description='需要确认或跳过的原因')


class GetAIBuddyModelArchitectureCandidateDetail(AIBuddyModelArchitectureComparison):
    """仅在本次预览中可选的目录版本"""

    candidate_id: str = Field(description='候选版本标识')


class GetAIBuddyModelArchitectureItemDetail(AIBuddyModelArchitectureComparison):
    """单个模型的同步判断"""

    id: int = Field(description='模型记录 ID')
    provider_name: str = Field(description='供应商名称')
    candidates: list[GetAIBuddyModelArchitectureCandidateDetail] = Field(default_factory=list, description='待选版本')


class GetAIBuddyModelArchitecturePreviewDetail(SchemaBase):
    """平台模型能力差异预览"""

    preview_id: UUID | None = Field(None, description='可提交的预览 ID')
    catalog_version: str | None = Field(None, description='本次模型目录版本，未读取目录时为空')
    unchanged: int = Field(0, description='无变化数量')
    items: list[GetAIBuddyModelArchitectureItemDetail] = Field(default_factory=list, description='有变化或跳过的模型')
