-- 智标 BidAI MySQL 初始化脚本（容器首次启动自动执行）
-- 注意：本地开发模式 bid-app 使用 SQLAlchemy create_all 自动建表；
-- 此脚本用于 docker-compose MySQL 场景的建库与字符集设置，业务表由服务启动时自动创建。
CREATE DATABASE IF NOT EXISTS bidai CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- MySQL 8 默认已含 utf8mb4，以下保证连接行为一致
SET GLOBAL character_set_server = utf8mb4;
SET GLOBAL collation_server = utf8mb4_unicode_ci;
