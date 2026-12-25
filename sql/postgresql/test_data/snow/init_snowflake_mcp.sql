-- 公开查询仅开放指定工具，天气和个人协作服务配置完成后再启用
insert into ai_buddy_mcp (id, user_id, name, url, description, timeout, read_timeout, tool_prefix, category, icon, sort, enabled, tool_policies, type, include_instructions, created_time)
select v.id, 0, v.name, v.url, v.description, 30, 120, v.tool_prefix, v.category, v.icon, v.sort, v.enabled, v.tool_policies, 2, false, now()
from (values
    (2147098509659216113, '公开资料查询', 'https://mcp.exa.ai/mcp', '查找办事指南、开放时间和公开报价，附上来源链接', 'exa', '信息查询', '🔎', 10, true, '{"*":"deny","web_search_exa":"allow"}'::jsonb),
    (2147098509659216114, '航班比价', 'https://mcp.kiwi.com/', '按日期和城市比较机票价格、起降时间和中转次数', 'kiwi', '差旅出行', '✈️', 20, true, '{"*":"deny","search-flight":"allow"}'::jsonb),
    (2147098509659216115, '汇率换算', 'https://mcp.frankfurter.dev/', '按消费日期查参考汇率，估算境外差旅和采购费用', 'fx', '财务报销', '💱', 30, true, '{"*":"deny","convert":"allow","get_rates":"allow","list_currencies":"allow"}'::jsonb),
    (2147098509659216116, '天气预报', 'https://mcp.meteosource.com/mcp', '查询目的地气温、降雨和空气质量，安排出行或户外活动', 'weather', '差旅出行', '🌤️', 40, false, '{"*":"deny","search_places":"allow","get_forecast":"allow","get_air_quality":"allow"}'::jsonb),
    (2147098509659216117, '飞书云文档', 'https://mcp.feishu.cn/mcp', '查找公司制度和共享文档，整理会议纪要并更新项目进度', 'feishu', '团队协作', '📄', 50, false, null),
    (2147098509659216118, 'Todoist 待办', 'https://ai.todoist.net/mcp', '查看今日待办，把会议行动项加入清单并设置截止日期', 'todoist', '日常办公', '✅', 60, false, null)
) as v(id, name, url, description, tool_prefix, category, icon, sort, enabled, tool_policies)
where not exists (
    select 1 from ai_buddy_mcp t
    where t.user_id = 0 and t.name = v.name and t.deleted = 0
)
on conflict do nothing;
