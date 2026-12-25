from typing import Any

from backend.plugin.ai_buddy.enums import AIBuddyOrigin
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam, AIBuddyForwardedPropsParam


def build_turn_context(
    *,
    forwarded_props: AIBuddyForwardedPropsParam,
    origin: AIBuddyOrigin = AIBuddyOrigin.web,
) -> dict[str, Any]:
    """
    生成本轮实际使用的组合，不写回对话偏好

    :param forwarded_props: 本轮扩展参数
    :param origin: 本轮来源
    :return:
    """
    workspace_ref = None
    mcp_ids: list[int] = []
    tool_policies = None
    agent_mode = None
    thinking = None
    web_search = None
    if isinstance(forwarded_props, AIBuddyChatForwardedPropsParam):
        mcp_ids = list(forwarded_props.mcp_ids or [])
        tool_policies = forwarded_props.tool_policies
        agent_mode = forwarded_props.agent_mode
        thinking = forwarded_props.thinking
        web_search = forwarded_props.web_search
        if forwarded_props.workspace_ref is not None:
            workspace_ref = {
                'kind': forwarded_props.workspace_ref.kind,
                'id': forwarded_props.workspace_ref.id,
            }
    return {
        'origin': origin,
        'provider_id': forwarded_props.provider_id,
        'model_id': forwarded_props.model_id,
        'generation_type': forwarded_props.generation_type,
        'agent_mode': agent_mode,
        'thinking': thinking,
        'web_search': web_search,
        'mcp_ids': mcp_ids,
        **({'tool_policies': tool_policies} if mcp_ids and tool_policies else {}),
        'workspace_ref': workspace_ref,
        **(
            {'quote': forwarded_props.quote.model_dump(by_alias=True, exclude_none=True)}
            if isinstance(forwarded_props, AIBuddyChatForwardedPropsParam) and forwarded_props.quote is not None
            else {}
        ),
    }
