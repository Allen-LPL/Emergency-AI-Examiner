-- 为 speaker_role_maps 追加声纹相关列; 现有部署执行一次即可.
-- 全新环境会通过 Base.metadata.create_all 自带这些列, 无需执行.
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION;
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS suggested_role VARCHAR(32);
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS locked BOOLEAN DEFAULT FALSE;
