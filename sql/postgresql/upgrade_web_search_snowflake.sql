-- 仅补齐缺少的搜索配置，不修改已有密钥和策略
insert into sys_config (id, name, type, "key", value, is_frontend, remark, created_time, updated_time)
values
(2147098509659230121, '百度千帆 API Key', 'AI', 'AI_BUDDY_BAIDU_API_KEY', '', false, null, now(), null),
(2147098509659230122, '豆包搜索 API Key', 'AI', 'AI_BUDDY_DOUBAO_API_KEY', '', false, null, now(), null),
(2147098509659230123, '博查 API Key', 'AI', 'AI_BUDDY_BOCHA_API_KEY', '', false, null, now(), null),
(2147098509659230124, '联网搜索策略', 'AI', 'AI_BUDDY_SEARCH_POLICY', '{}', false, null, now(), null)
on conflict do nothing;
