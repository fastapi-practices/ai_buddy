-- 兼容早期索引表，保留历史记录
ALTER TABLE IF EXISTS ai_buddy_knowledge_index
    ADD COLUMN IF NOT EXISTS details JSONB NOT NULL DEFAULT '{}'::jsonb;

-- 旧版非空列仅有 ORM 默认值，新版插入时由数据库提供默认值
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'ai_buddy_knowledge_index'
          AND column_name = 'sample'
          AND column_default IS NULL
    ) THEN
        ALTER TABLE ai_buddy_knowledge_index ALTER COLUMN sample SET DEFAULT FALSE;
    END IF;
END $$;
