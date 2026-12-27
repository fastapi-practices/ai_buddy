delete from sys_menu
where name in (
    'AIBuddyDefaultModel',
    'EditAIBuddyDefaultModel',
    'AIBuddyModelService',
    'AddAIBuddyProvider',
    'EditAIBuddyProvider',
    'DeleteAIBuddyProvider',
    'AddAIBuddyModel',
    'EditAIBuddyModel',
    'DeleteAIBuddyModel',
    'AIBuddyQuickPhraseManage',
    'AddAIBuddyQuickPhrase',
    'EditAIBuddyQuickPhrase',
    'DeleteAIBuddyQuickPhrase',
    'AIBuddyMcpManage',
    'AddAIBuddyMcp',
    'EditAIBuddyMcp',
    'QueryAIBuddyMcp',
    'DeleteAIBuddyMcp',
    'AIBuddyConfigManage',
    'EditAIBuddyConfig',
    'AIBuddyKnowledgeManage',
    'AddAIBuddyKnowledge',
    'EditAIBuddyKnowledge',
    'DeleteAIBuddyKnowledge',
    'AIBuddySkillManage',
    'AddAIBuddySkill',
    'DeleteAIBuddySkill',
    'AIBuddyAssistantManage',
    'AddAIBuddyAssistant',
    'EditAIBuddyAssistant',
    'DeleteAIBuddyAssistant',
    'AIBuddyExpertManage',
    'AddAIBuddyExpert',
    'EditAIBuddyExpert',
    'DeleteAIBuddyExpert',
    'AIBuddySubagentManage',
    'AddAIBuddySubagent',
    'EditAIBuddySubagent',
    'DeleteAIBuddySubagent',
    'AIBuddyPermissionProfileManage',
    'AddAIBuddyPermissionProfile',
    'EditAIBuddyPermissionProfile',
    'DeleteAIBuddyPermissionProfile'
);

delete from sys_menu where name = 'PluginAIBuddy';

delete from sys_config
where "key" in (
    'AI_BUDDY_CONFIG_STATUS',
    'AI_BUDDY_BAIDU_API_KEY',
    'AI_BUDDY_DOUBAO_API_KEY',
    'AI_BUDDY_BOCHA_API_KEY',
    'AI_BUDDY_SEARCH_POLICY',
    'AI_BUDDY_EXA_API_KEY',
    'AI_BUDDY_TAVILY_API_KEY',
    'AI_BUDDY_HTTP_MAX_RETRIES',
    'AI_BUDDY_MCP_MAX_RETRIES',
    'AI_BUDDY_COMPACTION_KEEP_MESSAGES',
    'AI_BUDDY_COMPACTION_MAX_MESSAGES',
    'AI_BUDDY_DOCUMENT_EXTRACT_BACKEND',
    'AI_BUDDY_UNSTRUCTURED_API_URL',
    'AI_BUDDY_UNSTRUCTURED_API_KEY',
    'AI_BUDDY_MARKITDOWN_DOCINTEL_ENDPOINT',
    'AI_BUDDY_MARKITDOWN_DOCINTEL_API_KEY',
    'AI_BUDDY_MINERU_API_KEY',
    'AI_BUDDY_OPEN_MINERU_API_URL',
    'AI_BUDDY_OPEN_MINERU_API_KEY',
    'AI_BUDDY_DOC2X_API_URL',
    'AI_BUDDY_DOC2X_API_KEY',
    'AI_BUDDY_MISTRAL_API_URL',
    'AI_BUDDY_MISTRAL_API_KEY',
    'AI_BUDDY_EMBEDDING_BACKEND',
    'AI_BUDDY_ONNX_EMBEDDING_MODEL',
    'AI_BUDDY_OCR_BACKEND',
    'AI_BUDDY_PADDLEOCR_API_URL',
    'AI_BUDDY_RAG_CHUNK_CHARS',
    'AI_BUDDY_RAG_CHUNK_OVERLAP',
    'AI_BUDDY_RAG_TOP_K',
    'AI_BUDDY_AGENT_DURABILITY_ENABLED',
    'AI_BUDDY_AGENT_DURABILITY_RECOVERY_ENABLED',
    'AI_BUDDY_AGENT_DURABILITY_RECOVERY_INTERVAL_SECONDS',
    'AI_BUDDY_AGENT_DURABILITY_STALE_SECONDS',
    'AI_BUDDY_KEENABLE_API_KEY',
    'AI_BUDDY_KNOWLEDGE_MAX_FILES',
    'AI_BUDDY_KNOWLEDGE_MAX_TOTAL_BYTES',
    'AI_BUDDY_KNOWLEDGE_MAX_PDF_PAGES',
    'AI_BUDDY_KNOWLEDGE_MAX_IMAGES',
    'AI_BUDDY_KNOWLEDGE_MAX_IMAGE_BYTES',
    'AI_BUDDY_KNOWLEDGE_MAX_IMAGE_PIXELS',
    'AI_BUDDY_OCR_TIMEOUT_SECONDS',
    'AI_BUDDY_AGENT_FALLBACK_MODELS',
    'AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_ENABLED',
    'AI_BUDDY_AGENT_DYNAMIC_SUBAGENTS_MAX',
    'AI_BUDDY_AGENT_SUBAGENT_REQUEST_LIMIT',
    'AI_BUDDY_AGENT_SUBAGENT_TOOL_CALLS_LIMIT',
    'AI_BUDDY_AGENT_SUBAGENT_TOKEN_LIMIT'
);

select setval(
    pg_get_serial_sequence('sys_menu', 'id'),
    coalesce((select id from sys_menu where id > 0 order by id desc limit 1), 0) + 1,
    false
);
select setval(
    pg_get_serial_sequence('sys_config', 'id'),
    coalesce((select id from sys_config where id > 0 order by id desc limit 1), 0) + 1,
    false
);

drop table if exists ai_buddy_memory_operation;
drop table if exists ai_buddy_memory_file;
drop table if exists ai_buddy_memory_metadata;
drop table if exists ai_buddy_memory_operations;
drop table if exists ai_buddy_memory;
drop sequence if exists ai_buddy_memory_versions;
drop table if exists ai_buddy_message_error;
drop table if exists ai_buddy_message;
drop table if exists ai_buddy_follow_up;
drop table if exists ai_buddy_conversation;
drop table if exists ai_buddy_artifact;
drop table if exists ai_buddy_knowledge_page;
drop table if exists ai_buddy_knowledge_strategy;
drop table if exists ai_buddy_knowledge_publication;
drop table if exists ai_buddy_knowledge_index;
drop table if exists ai_buddy_knowledge;
drop table if exists ai_buddy_knowledge_base;
drop table if exists ai_buddy_skill;
drop table if exists ai_buddy_assistant;
drop table if exists ai_buddy_expert;
drop table if exists ai_buddy_subagent;
drop table if exists ai_buddy_channel_user;
drop table if exists ai_buddy_channel;
drop table if exists ai_buddy_cron;
drop table if exists ai_buddy_quick_phrase;
drop table if exists ai_buddy_permission_rule;
drop table if exists ai_buddy_permission_profile;
drop table if exists ai_buddy_default_model;
drop table if exists ai_buddy_model;
drop table if exists ai_buddy_provider;
drop table if exists ai_buddy_mcp;
drop table if exists ai_buddy_project;

drop table if exists ai_buddy_workspace_file;
drop table if exists ai_buddy_workspace;

drop table if exists ai_buddy_sandbox_workspace;
drop table if exists ai_buddy_step_tool_effect;
drop table if exists ai_buddy_step_snapshot;
drop table if exists ai_buddy_step_message;
drop table if exists ai_buddy_step_event;
drop table if exists ai_buddy_step_run;
drop table if exists ai_buddy_object_audit;
drop table if exists ai_buddy_object_ref;
drop table if exists ai_buddy_object;
drop table if exists ai_buddy_conversation_audit;
drop table if exists ai_buddy_approval_audit;
drop table if exists ai_buddy_mcp_oauth;
drop table if exists ai_buddy_mcp_oauth_config;

DROP TABLE IF EXISTS ai_buddy_approval_audit;

DROP TABLE IF EXISTS ai_buddy_mcp_oauth;
DROP TABLE IF EXISTS ai_buddy_mcp_oauth_config;
