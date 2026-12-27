from pydantic_ai import InstructionPart
from pydantic_ai.capabilities import Capability

from backend.plugin.ai_buddy.agent.capabilities.sandbox_tools import sandbox_tools_enabled
from backend.plugin.ai_buddy.dataclasses import CapabilityContext, CapabilityResult
from backend.plugin.ai_buddy.enums import AIBuddyAgentMode, AIBuddyWebSearchType
from backend.plugin.ai_buddy.schema.chat import AIBuddyChatForwardedPropsParam

_CHAT_CONSTRAINTS = (
    '当前是对话模式，围绕用户的问题进行解释、讨论、总结和轻量起草，直接回复有用的内容。'
    '可以根据需要使用资料检索和用户已选择的业务工具。'
    '不要自动启动任务规划、子代理或工具编排，不要主动保存或修改工作产物。'
    '需要持续执行多步任务、批量处理或保存产物时，提示用户切换工作模式。'
    '不要声称已经访问本机文件、修改仓库或执行 shell。'
)

_WORK_CONSTRAINTS = (
    '当前是工作模式，以资料、文档、数据和产物为任务对象。'
    '优先使用技能、知识检索、产物写入，以及已连接的业务工具完成任务。'
    '需要计算、整理数据或批量调用工具时，可以使用已提供的 run_code；'
    '它是受限的工具编排环境，不提供项目磁盘工作区、shell 或任意第三方 Python 库。'
    '仅当提供 local_shell 时可请求访问用户授权的本地工作目录，使用相对路径。'
    '仅在用户明确要求时请求本机执行。目录在当前会话内可复用，默认断网，工具和联网由用户授权。'
    '本机请求被拒或失败时不得自行切换到云端。仅当用户选择改用云端时才重新调用 bash，不同步本地文件。'
    '交付可使用的结果；需要保存时写入产物，并说明来源、实际完成的操作和未完成的限制。'
)
_SANDBOX_CONSTRAINTS = (
    '需要生成或修改 Excel、PPT、Word、PDF 文件时，先加载对应技能，调用 install_skill 把技能包复制进沙箱，'
    '再按技能文档用 bash 运行其中的脚本，最后用 deliver_file 把成品交付给用户，不要用文本产物代替文件。'
    '沙箱是与项目仓库隔离的服务端环境，默认没有网络，所需依赖已预装，不能安装新依赖。'
    '沙箱里没有表格计算引擎和页面渲染器，公式不会被重算、版面无法目视检查，交付时如实说明。'
    '用户上传的 Office 附件已转为文本供你阅读，需要处理原文件时用 import_attachment 导入沙箱。'
)
_DEFAULT_ROLE = '你是办公工作助手，负责调研、写作、规划、整理知识和产物。'


def build_work_context_capability(ctx: CapabilityContext) -> CapabilityResult:
    """
    注入产品约束、角色、项目和对话目标

    :param ctx: 能力构建上下文
    :return:
    """
    if not isinstance(ctx.forwarded_props, AIBuddyChatForwardedPropsParam):
        return CapabilityResult(capability=None)

    chat = ctx.forwarded_props.agent_mode == AIBuddyAgentMode.chat
    parts = [_CHAT_CONSTRAINTS if chat else _WORK_CONSTRAINTS]
    if ctx.forwarded_props.web_search != AIBuddyWebSearchType.smart:
        parts.append('本轮已关闭联网搜索。不要借助其他工具搜索公开网络，也不要声称已联网核实。')
    else:
        parts.append(
            '本轮允许联网搜索。涉及公开的时效信息或用户明确要求查证时，请搜索并附来源。'
            '内部事务优先检索已授权资料，不要把内部信息发送到公开网络。'
        )
    if sandbox_tools_enabled(ctx):
        parts.append(_SANDBOX_CONSTRAINTS)
    if ctx.assistant_name:
        parts.append(f'当前助手：{ctx.assistant_name}')
    if ctx.assistant_prompt:
        parts.append(ctx.assistant_prompt)
    elif not ctx.assistant_name:
        parts.append('你是对话助手，帮助用户问答、讨论和起草内容。' if chat else _DEFAULT_ROLE)
    if ctx.project_name:
        parts.append(f'当前项目：{ctx.project_name}')
    if ctx.conversation_goal:
        parts.append(f'对话目标：{ctx.conversation_goal}')
    return CapabilityResult(
        capability=Capability(
            id='work-context',
            description='产品约束与当前会话工作上下文',
            instructions=InstructionPart('\n'.join(parts), on_change='append'),
        )
    )
