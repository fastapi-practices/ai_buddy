-- 记录模型能力同步基线与手动清空的字段，旧模型维持原配置
ALTER TABLE IF EXISTS ai_buddy_model ADD COLUMN IF NOT EXISTS architecture_baseline JSONB;
