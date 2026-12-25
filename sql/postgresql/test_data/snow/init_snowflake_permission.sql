-- 只为本次新增的系统预设创建规则，保留已有预设及其规则
with new_profiles as (
    insert into ai_buddy_permission_profile (id, user_id, code, name, description, builtin, status, sort, created_time)
    select v.id, 0, v.code, v.name, v.description, true, 1, v.sort, now()
    from (values
        (2147098509659230001, 'strict', '严格', '常用只读工具直接执行。写入、命令和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 30),
        (2147098509659230002, 'balanced', '平衡', '常用只读工具和记忆写入直接执行。文件与资源修改、命令和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 20),
        (2147098509659230003, 'convenience', '便捷', '允许常用读写和资源维护。命令、安装技能和未列出的工具需确认，禁用删除定时任务和删除记忆文件的工具', 10)
    ) as v(id, code, name, description, sort)
    where not exists (
        select 1 from ai_buddy_permission_profile p
        where p.user_id = 0 and p.code = v.code and p.deleted = 0
    )
    on conflict do nothing
    returning id, code
)
insert into ai_buddy_permission_rule (id, profile_id, tool_name, action, match_kind, match_value, priority, enabled, created_time)
select case p.code
           when 'strict' then 2147098509659240000
           when 'balanced' then 2147098509659240036
           when 'convenience' then 2147098509659240072
       end + r.tool_no,
       p.id, r.tool_name,
       case p.code
           when 'strict' then r.strict_action
           when 'balanced' then r.balanced_action
           when 'convenience' then r.convenience_action
       end,
       'any', '', 0, true, now()
from new_profiles p
cross join (values
    (1, '*', 'ask', 'ask', 'ask'),
    (2, 'read', 'allow', 'allow', 'allow'),
    (3, 'ls', 'allow', 'allow', 'allow'),
    (4, 'list_resources', 'allow', 'allow', 'allow'),
    (5, 'read_memory', 'allow', 'allow', 'allow'),
    (6, 'search_memory', 'allow', 'allow', 'allow'),
    (7, 'search_knowledge', 'allow', 'allow', 'allow'),
    (8, 'get_knowledge', 'allow', 'allow', 'allow'),
    (9, 'get_current_time', 'allow', 'allow', 'allow'),
    (10, 'load_capability', 'allow', 'allow', 'allow'),
    (11, 'list_artifacts', 'allow', 'allow', 'allow'),
    (12, 'get_artifact', 'allow', 'allow', 'allow'),
    (13, 'read_skill_file', 'allow', 'allow', 'allow'),
    (14, 'write', 'ask', 'ask', 'allow'),
    (15, 'edit', 'ask', 'ask', 'allow'),
    (16, 'bash', 'ask', 'ask', 'ask'),
    (17, 'install_skill', 'ask', 'ask', 'ask'),
    (20, 'write_artifact', 'ask', 'ask', 'allow'),
    (21, 'deliver_file', 'ask', 'ask', 'allow'),
    (22, 'import_attachment', 'ask', 'ask', 'allow'),
    (23, 'create_cron', 'ask', 'ask', 'allow'),
    (24, 'set_cron_enabled', 'ask', 'ask', 'allow'),
    (25, 'delete_cron', 'deny', 'deny', 'deny'),
    (26, 'create_assistant', 'ask', 'ask', 'allow'),
    (27, 'update_assistant', 'ask', 'ask', 'allow'),
    (28, 'create_expert', 'ask', 'ask', 'allow'),
    (29, 'update_expert', 'ask', 'ask', 'allow'),
    (30, 'create_skill', 'ask', 'ask', 'allow'),
    (31, 'update_skill', 'ask', 'ask', 'allow'),
    (32, 'write_memory', 'ask', 'allow', 'allow'),
    (34, 'delete_memory', 'deny', 'deny', 'deny')
) as r(tool_no, tool_name, strict_action, balanced_action, convenience_action);
