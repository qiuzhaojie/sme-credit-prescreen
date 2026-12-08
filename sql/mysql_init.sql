-- =============================================================
-- MySQL 初始化脚本（仅建库与字符集设置）
-- 使用方法：
--   1. mysql -u root -p < sql/mysql_init.sql
--   2. 打开 config.py，把 DATABASE_URL 改成：
--      mysql+pymysql://root:密码@localhost:3306/credit_prep?charset=utf8mb4
--   3. requirements.txt 里取消 pymysql 注释，重新 pip install -r requirements.txt
--   4. python seed_data.py 重新导入样例数据（表结构由 ORM 自动建，不用手工建表）
-- =============================================================
CREATE DATABASE IF NOT EXISTS credit_prep
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;
