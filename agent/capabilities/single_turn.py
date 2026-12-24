from typing import Any

from pydantic_ai.capabilities import AbstractCapability, RaiseContentFilterError
from pydantic_ai.models import Model
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.conf import settings
from backend.plugin.ai_buddy.agent.capabilities.base import build_instrumentation
from backend.plugin.ai_buddy.agent.capabilities.extensions import build_extension_capabilities
from backend.plugin.ai_buddy.dataclasses import AIBuddyInvocationContext, CapabilityContext
from backend.plugin.ai_buddy.enums import AIBuddyUsageSource
from backend.plugin.ai_buddy.provider.base import ProviderAdapter
from backend.plugin.ai_buddy.schema.chat import AIBuddyForwardedPropsParam


async def assemble_single_turn_capabilities(
    *,
    db: AsyncSession,
    adapter: ProviderAdapter,
    model: Model,
    forwarded_props: AIBuddyForwardedPropsParam,
    invocation: AIBuddyInvocationContext | None,
    usage_source: AIBuddyUsageSource | None = None,
) -> list[AbstractCapability[Any]]:
    """
    为直接生图、润色和视觉识别装配模型运行能力

    :param db: 数据库会话
    :param adapter: 供应商适配器
    :param model: 本轮模型
    :param forwarded_props: 模型调用参数
    :param invocation: 已解析的调用身份和模型归属
    :param usage_source: 独立归集的用量来源
    :return:
    """
    context = CapabilityContext(
        db=db,
        adapter=adapter,
        forwarded_props=forwarded_props,
        user_id=invocation.user_id if invocation else None,
        is_superuser=invocation.is_superuser if invocation else False,
        supports_tools=False,
        supported_native_tools=frozenset(),
        supports_image_output=bool(model.profile.get('supports_image_output', False)),
        has_builtin_tools=False,
        model=model,
        conversation_id=invocation.conversation_id if invocation else None,
        usage_source=usage_source,
    )
    capabilities: list[AbstractCapability[Any]] = [RaiseContentFilterError()]
    if settings.AI_BUDDY_AGENT_INSTRUMENTATION_ENABLED:
        capabilities.append(build_instrumentation())
    extensions = await build_extension_capabilities(context=context)
    capabilities.extend(result.capability for result in extensions if result.capability is not None)
    return capabilities
