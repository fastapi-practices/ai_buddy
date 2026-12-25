-- 只为本次新增的系统预设创建规则，保留已有预设及其规则
with new_profiles as (
    insert into ai_buddy_permission_profile (user_id, code, name, description, builtin, status, sort, created_time)
    select 0, v.code, v.name, v.description, true, 1, v.sort, now()
    from (values
        ('strict', '严格', '常用只读工具直接执行。写入、命令和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 30),
        ('balanced', '平衡', '常用只读工具和记忆写入直接执行。文件与资源修改、命令和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 20),
        ('convenience', '便捷', '允许常用读写和资源维护。命令、安装技能和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 10)
    ) as v(code, name, description, sort)
    where not exists (
        select 1 from ai_buddy_permission_profile p
        where p.user_id = 0 and p.code = v.code and p.deleted = 0
    )
    returning id, code
)
insert into ai_buddy_permission_rule (profile_id, tool_name, action, match_kind, match_value, priority, enabled, created_time)
select p.id, r.tool_name,
       case p.code
           when 'strict' then r.strict_action
           when 'balanced' then r.balanced_action
           when 'convenience' then r.convenience_action
       end,
       'any', '', 0, true, now()
from new_profiles p
cross join (values
    ('*', 'ask', 'ask', 'ask'),
    ('read', 'allow', 'allow', 'allow'),
    ('ls', 'allow', 'allow', 'allow'),
    ('list_resources', 'allow', 'allow', 'allow'),
    ('read_memory', 'allow', 'allow', 'allow'),
    ('search_memory', 'allow', 'allow', 'allow'),
    ('search_knowledge', 'allow', 'allow', 'allow'),
    ('get_knowledge', 'allow', 'allow', 'allow'),
    ('get_current_time', 'allow', 'allow', 'allow'),
    ('load_capability', 'allow', 'allow', 'allow'),
    ('list_artifacts', 'allow', 'allow', 'allow'),
    ('get_artifact', 'allow', 'allow', 'allow'),
    ('read_skill_file', 'allow', 'allow', 'allow'),
    ('write', 'ask', 'ask', 'allow'),
    ('edit', 'ask', 'ask', 'allow'),
    ('bash', 'ask', 'ask', 'ask'),
    ('install_skill', 'ask', 'ask', 'ask'),
    ('write_artifact', 'ask', 'ask', 'allow'),
    ('deliver_file', 'ask', 'ask', 'allow'),
    ('import_attachment', 'ask', 'ask', 'allow'),
    ('create_cron', 'ask', 'ask', 'allow'),
    ('set_cron_enabled', 'ask', 'ask', 'allow'),
    ('delete_cron', 'deny', 'deny', 'deny'),
    ('create_assistant', 'ask', 'ask', 'allow'),
    ('update_assistant', 'ask', 'ask', 'allow'),
    ('create_expert', 'ask', 'ask', 'allow'),
    ('update_expert', 'ask', 'ask', 'allow'),
    ('create_skill', 'ask', 'ask', 'allow'),
    ('update_skill', 'ask', 'ask', 'allow'),
    ('write_memory', 'ask', 'allow', 'allow'),
    ('delete_memory', 'deny', 'deny', 'deny')
) as r(tool_name, strict_action, balanced_action, convenience_action);
