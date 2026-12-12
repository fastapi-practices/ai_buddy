from dataclasses import dataclass

from pydantic_ai import CapabilityEvent, RunContext
from pydantic_ai.capabilities import AbstractCapability, CompactionRequest, CompactionResult, CompactionThreshold
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai_harness.compaction import (
    DEFAULT_CONTEXT_WINDOW,
    ClearToolResults,
    CompactOnRequest,
    DeduplicateFileReads,
    FallbackCompaction,
    RelevanceCompaction,
    SlidingWindowCompaction,
    SummarizingCompaction,
    TieredCompaction,
    estimate_token_count,
)

from backend.core.conf import settings
from backend.plugin.ai_buddy.agent.capabilities.base import function_tools_allowed
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult, ChatAgentDeps
from backend.plugin.ai_buddy.enums import AIBuddyChatGenerationType

# 限制摘要请求中的旧工具结果长度，避免长日志挤占上下文
_SUMMARY_TOOL_RETURN_MAX_CHARS = 500
_COMPACTION_FRACTION = 0.85
# 历史低于该估算 token 数时拒绝模型的压缩请求，避免为收益很小的压缩多发一次摘要调用
_COMPACT_ON_REQUEST_MIN_TOKENS = 20_000
_COMPACT_ON_REQUEST_MAX_PER_RUN = 2
# 阶段性压缩只需保留紧邻的几条消息，沿用自动压缩的保留数会让消息少而体量大的历史压不掉
_COMPACT_ON_REQUEST_KEEP_MESSAGES = 6


@dataclass(kw_only=True)
class BuddyCompactionCompleted(
    CapabilityEvent,
    namespace='buddy_compaction',
    name='completed',
):
    """实际压缩完成后的数量变化"""

    messages_before: int
    messages_after: int
    tokens_before: int
    tokens_after: int


@dataclass(kw_only=True)
class BuddyCompaction(AbstractCapability[ChatAgentDeps]):
    """按触发原因选择压缩策略，并向客户端报告实际变化"""

    automatic: AbstractCapability[ChatAgentDeps]
    max_messages: int | None = None
    window: SlidingWindowCompaction[ChatAgentDeps] | None = None

    async def prepare_model_request(
        self, ctx: RunContext[ChatAgentDeps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """
        在 SDK 的 token 阈值之外保留消息数量触发条件

        :param ctx: 运行上下文
        :param request_context: 请求上下文
        :return:
        """
        if self.max_messages is not None and len(request_context.messages) > self.max_messages:
            ctx.request_compaction(reason='threshold')
        return request_context

    async def compact_history(
        self, ctx: RunContext[ChatAgentDeps], request: CompactionRequest
    ) -> CompactionResult | None:
        """
        压缩历史并保留 SDK 的用量、焦点和压缩记录

        :param ctx: 运行上下文
        :param request: 压缩请求
        :return:
        """
        if request.reason == 'model_requested' and self.window is not None:
            keep = min(self.window.keep_messages, _COMPACT_ON_REQUEST_KEEP_MESSAGES)
            strategy = FallbackCompaction(
                fallback_chain=[
                    SummarizingCompaction(keep_messages=keep, tool_return_max_chars=_SUMMARY_TOOL_RETURN_MAX_CHARS),
                    SlidingWindowCompaction(keep_messages=keep),
                ]
            )
            result = await strategy.compact_history(ctx, request)
        else:
            result = await self.automatic.compact_history(ctx, request)
            # 仅消息数超限时，分层策略会因 token 仍在预算内而跳过所有层
            if (
                result is None
                and self.window is not None
                and self.max_messages is not None
                and len(request.messages) > self.max_messages
            ):
                result = await self.window.compact_history(ctx, request)
        if result is None:
            return None

        before = estimate_token_count(request.messages)
        after = estimate_token_count(result.messages)
        if len(request.messages) != len(result.messages) or before != after:
            await ctx.emit(
                BuddyCompactionCompleted(
                    messages_before=len(request.messages),
                    messages_after=len(result.messages),
                    tokens_before=before,
                    tokens_after=after,
                )
            )
        return result


def _workspace_read_key(call: ToolCallPart) -> str | None:
    """
    将知识和产物读取映射为去重键

    :param call: 模型工具调用
    :return:
    """
    args = call.args_as_dict()
    if call.tool_name == 'get_knowledge':
        knowledge_id = args.get('knowledge_id')
        return None if knowledge_id is None else f'knowledge:{knowledge_id}'
    if call.tool_name == 'get_artifact':
        artifact_id = args.get('artifact_id')
        return None if artifact_id is None else f'artifact:{artifact_id}'
    return None


def build_compaction_capabilities(ctx: CapabilityContext) -> list[CapabilityResult]:
    """
    先清工具结果和重复读取，必要时再滑动窗口或摘要

    :param ctx: 能力构建上下文
    :return:
    """
    if (
        ctx.forwarded_props.generation_type != AIBuddyChatGenerationType.text
        or ctx.forwarded_props.compaction_enabled is False
    ):
        return []

    window_size = ctx.context_window
    if window_size is None and (ctx.model is None or ctx.model.context_window is None):
        window_size = DEFAULT_CONTEXT_WINDOW
    threshold = CompactionThreshold(fraction=_COMPACTION_FRACTION, context_window=window_size)
    if ctx.forwarded_props.compaction_strategy == 'relevance':
        handler = BuddyCompaction(
            automatic=RelevanceCompaction(
                model=ctx.model,
                context_window=window_size,
                target_fraction=0.7,
                judge_concurrency=2,
            )
        )
    else:
        keep_messages = ctx.forwarded_props.compaction_keep_messages or settings.AI_BUDDY_COMPACTION_KEEP_MESSAGES
        window = SlidingWindowCompaction(keep_messages=keep_messages)
        handler = BuddyCompaction(
            max_messages=ctx.forwarded_props.compaction_max_messages or settings.AI_BUDDY_COMPACTION_MAX_MESSAGES,
            window=window,
            automatic=TieredCompaction(
                tiers=[
                    ClearToolResults(keep_pairs=4),
                    DeduplicateFileReads(file_key=_workspace_read_key),
                    window,
                    SummarizingCompaction(
                        keep_messages=keep_messages,
                        tool_return_max_chars=_SUMMARY_TOOL_RETURN_MAX_CHARS,
                    ),
                ],
                target_fraction=_COMPACTION_FRACTION,
                context_window=window_size,
            ),
        )
    return [CapabilityResult(capability=threshold), CapabilityResult(capability=handler)]


def build_compact_on_request_capability(ctx: CapabilityContext) -> CapabilityResult:
    """
    让模型在阶段性任务结束时主动请求摘要压缩

    :param ctx: 能力构建上下文
    :return:
    """
    if ctx.forwarded_props.generation_type != AIBuddyChatGenerationType.text:
        return CapabilityResult(capability=None)
    if ctx.forwarded_props.compaction_enabled is False or ctx.forwarded_props.compaction_strategy == 'relevance':
        return CapabilityResult(capability=None)
    if not function_tools_allowed(
        adapter=ctx.adapter, supports_tools=ctx.supports_tools, has_builtin_tools=ctx.has_builtin_tools
    ):
        return CapabilityResult(capability=None)

    return CapabilityResult(
        capability=CompactOnRequest(
            min_tokens=_COMPACT_ON_REQUEST_MIN_TOKENS,
            max_per_run=_COMPACT_ON_REQUEST_MAX_PER_RUN,
        ),
        introduces_function_tool_source=True,
    )
