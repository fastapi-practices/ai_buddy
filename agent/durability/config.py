from backend.core.conf import settings
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam
from backend.plugin.ai_buddy.utils.run_timeout import resolve_run_timeout

DURABILITY_AGENT_NAME = 'ai_buddy_work'
"""步骤持久化记录的 Agent 名，崩溃恢复按它定位运行"""


RECOVERY_PROPS_KEY = 'buddy_recovery_v1'
"""只在服务端运行记录中保存恢复参数，避免进入公开的消息上下文"""


def build_recovery_metadata(forwarded_props: AIBuddyChatForwardedPropsParam) -> dict[str, str]:
    """按白名单保存实际模型和运行配置，不记录供应商扩展请求体、引用正文或客户端工具参数"""
    if forwarded_props.extra_body:
        # 无法安全重建任意供应商扩展参数，保留步骤记录供用户手动继续
        return {}
    snapshot = forwarded_props.model_copy(update={'run_timeout': resolve_run_timeout(forwarded_props.run_timeout)})
    return {
        RECOVERY_PROPS_KEY: snapshot.model_dump_json(
            include={
                'provider_id',
                'model_id',
                'generation_type',
                'agent_mode',
                'assistant_id',
                'project_id',
                'thinking',
                'thinking_summary',
                'web_search',
                'workspace_ref',
                'mcp_ids',
                'mcp_approve_writes',
                'tool_policies',
                'permission_profile_id',
                'memory_enabled',
                'advisor_model',
                'file_understanding_model',
                'cache_enabled',
                'background_subagents_enabled',
                'durability_enabled',
                'run_timeout',
                'request_timeout',
                'compaction_enabled',
                'compaction_strategy',
                'compaction_keep_messages',
                'compaction_max_messages',
                'max_tokens',
                'temperature',
                'top_p',
                'timeout',
                'seed',
                'presence_penalty',
                'frequency_penalty',
                'logit_bias',
                'stop_sequences',
            },
        )
    }


def durability_enabled(forwarded_props: object | None = None) -> bool:
    """
    解析容灾开关，服务端默认值为准，请求参数可显式覆盖

    :param forwarded_props: 本轮扩展参数
    :return:
    """
    default = bool(settings.AI_BUDDY_AGENT_DURABILITY_ENABLED)
    if forwarded_props is None:
        return default
    override = getattr(forwarded_props, 'durability_enabled', None)
    if override is None:
        return default
    return bool(override)


def step_persistence_enabled(forwarded_props: object | None = None) -> bool:
    """
    步骤持久化是否启用，容灾执行会强制开启，历史检索依赖它落库

    :param forwarded_props: 本轮扩展参数
    :return:
    """
    return bool(settings.AI_BUDDY_AGENT_STEP_PERSISTENCE_ENABLED) or durability_enabled(forwarded_props)


def durability_recovery_enabled() -> bool:
    """
    是否开启崩溃恢复后台任务

    :return:
    """
    return bool(settings.AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED)


def durability_recovery_interval_seconds() -> int:
    """
    崩溃恢复后台任务的扫描间隔

    :return:
    """
    return max(5, int(settings.AI_BUDDY_AGENT_DURABILITY_RECOVERY_INTERVAL_SECONDS))


def durability_stale_seconds() -> int:
    """
    助手消息静默多久判定为中断

    :return:
    """
    return max(30, int(settings.AI_BUDDY_AGENT_DURABILITY_STALE_SECONDS))
