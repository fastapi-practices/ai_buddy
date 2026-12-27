from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from backend.plugin.ai_buddy.enums import (
    AIBuddyAgentMode,
    AIBuddyCapabilityScope,
    AIBuddyChatGenerationType,
    AIBuddyKnowledgeFileType,
    AIBuddyModelCapability,
    AIBuddyModelKind,
    AIBuddyModelModality,
    AIBuddyOrigin,
    AIBuddyProviderType,
    AIBuddyUsageSource,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ag_ui.core import RunAgentInput
    from pydantic_ai import ModelRequest, ModelResponse
    from pydantic_ai.capabilities import AbstractCapability
    from pydantic_ai.models import Model
    from pydantic_ai.native_tools import AbstractNativeTool
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.plugin.ai_buddy.agent.capabilities.base import CapabilityBuilder
    from backend.plugin.ai_buddy.model.conversation import AIBuddyConversation
    from backend.plugin.ai_buddy.model.message import AIBuddyMessage
    from backend.plugin.ai_buddy.provider.base import ProviderAdapter
    from backend.plugin.ai_buddy.schema.chat import AIBuddyForwardedPropsParam


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """归一后的通道入站消息"""

    external_id: str
    text: str
    raw: dict[str, Any]
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """已下载的远程文件"""

    data: bytes
    content_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class ProviderModelSnapshot:
    """供应商返回的模型标识"""

    id: str
    object: str | None = None
    created: int | None = None
    display_name: str | None = None
    kind: AIBuddyModelKind = AIBuddyModelKind.chat
    capabilities: tuple[AIBuddyModelCapability, ...] = ()
    input_modalities: tuple[AIBuddyModelModality, ...] = (AIBuddyModelModality.text,)
    context_window: int | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class SkillUpload:
    """解析后的技能目录"""

    name: str
    description: str
    version: str
    content: str
    body: str
    files: tuple[tuple[str, bytes], ...] = ()


@dataclass(frozen=True, slots=True)
class KnowledgeHit:
    """知识检索命中"""

    knowledge_id: int
    title: str
    source: str | None
    content: str
    score: float
    precise: bool = False
    chunk_index: int = 0
    collection: str = ''
    stamp: str = ''
    before: str = ''
    after: str = ''
    conditions: tuple[tuple[str, str], ...] = ()

    @property
    def snippet(self) -> str:
        """限制发给模型的命中片段长度"""
        return self.content[:1600]


@dataclass(frozen=True, slots=True)
class AIBuddyInvocationContext:
    """AI 调用策略上下文"""

    provider_id: int
    provider_type: AIBuddyProviderType
    provider_name: str
    model_pk: int
    model_id: str
    user_id: int
    is_superuser: bool = False
    mcp_ids: tuple[int, ...] = ()
    generation_type: AIBuddyChatGenerationType | None = None
    conversation_id: str | None = None
    agent_mode: AIBuddyAgentMode = AIBuddyAgentMode.work


@dataclass(slots=True)
class ChatAgentDeps:
    """聊天代理依赖"""

    user_id: int
    conversation_id: str | None = None
    state: dict[str, Any] = field(default_factory=dict)
    publish_user_input: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    assistant_message_id: int | None = None
    desktop_shell: Literal['sh', 'powershell'] | None = None
    has_frontend_tools: bool = False


@dataclass(slots=True)
class ChatConversationState:
    """聊天上下文状态"""

    conversation: AIBuddyConversation | None
    message_rows: list[AIBuddyMessage]
    model_messages: list[ModelRequest | ModelResponse]
    row_model_message_ranges: list[tuple[int, int]]


@dataclass(frozen=True, slots=True)
class ChatRunContext:
    """AG-UI 运行请求与已校验的业务扩展参数"""

    conversation_id: str
    forwarded_props: AIBuddyForwardedPropsParam
    run_input: RunAgentInput


@dataclass(frozen=True, slots=True)
class CapabilityContext:
    """能力构建上下文"""

    db: AsyncSession
    adapter: ProviderAdapter
    forwarded_props: AIBuddyForwardedPropsParam
    user_id: int | None
    is_superuser: bool
    supports_tools: bool
    supported_native_tools: frozenset[type[AbstractNativeTool]]
    supports_image_output: bool
    has_builtin_tools: bool
    model: Model | None = None
    conversation_id: str | None = None
    conversation_goal: str | None = None
    project_name: str | None = None
    assistant_name: str | None = None
    assistant_prompt: str | None = None
    context_window: int | None = None
    catalog_capabilities: frozenset[AIBuddyModelCapability] = frozenset()
    origin: AIBuddyOrigin = AIBuddyOrigin.web
    usage_source: AIBuddyUsageSource | None = None
    exit_stack: AsyncExitStack = field(default_factory=AsyncExitStack, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class CapabilityResult:
    """单个构建器的产出"""

    capability: AbstractCapability[Any] | None
    introduces_builtin_tool: bool = False
    introduces_function_tool_source: bool = False


@dataclass(frozen=True, slots=True)
class CapabilityRegistration:
    """声明一个能力构建器及其适用模式范围"""

    builder: CapabilityBuilder
    scope: AIBuddyCapabilityScope


@dataclass(frozen=True, slots=True)
class CapabilityAssembly:
    """一次能力装配的最终结果与能力组合标记"""

    capabilities: tuple[AbstractCapability[Any], ...]
    has_builtin_tools: bool
    has_function_tool_source: bool


@dataclass(frozen=True, slots=True)
class CompletionPersistenceContext:
    """普通聊天完成持久化上下文"""

    conversation_id: str
    user_id: int
    forwarded_props: AIBuddyForwardedPropsParam
    title: str
    assistant_message_id: int | None = None


@dataclass(frozen=True, slots=True)
class RegenerationPlan:
    """重生成成功时要提交的编辑和消息范围"""

    user_message_id: int
    replacement_text: str | None = None
    replace_start_index: int | None = None
    replace_end_index: int | None = None


@dataclass(frozen=True, slots=True)
class RegenerationPersistenceContext:
    """重生成完成持久化上下文"""

    conversation_id: str
    user_id: int
    forwarded_props: AIBuddyForwardedPropsParam
    assistant_message_id: int
    plan: RegenerationPlan


@dataclass(frozen=True, slots=True)
class KnowledgeSegment:
    """知识解析片段"""

    text: str | None = None
    image: bytes | None = None
    media_type: str | None = None
    placeholder: str | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeUpload:
    """解析后的知识文件"""

    title: str
    content: str
    source: str
    file_type: AIBuddyKnowledgeFileType
    segments: tuple[KnowledgeSegment, ...] = ()
    source_data: bytes = b''
    source_mime_type: str | None = None
