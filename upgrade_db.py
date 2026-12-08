# -*- coding: utf-8 -*-
"""
数据库升级脚本：为旧库文件补齐权限加固新增的表和字段（只增不删，不动现有数据）。

适用场景：用旧版数据库文件直接启动新代码时报 "no such column / no such table"。
运行方式：python upgrade_db.py

注意：全新部署不需要跑这个脚本，直接 python seed_data.py 即可。
"""
from sqlalchemy import text
from app import app, db

# 本次升级新增的列：表名 -> [(列名, 类型)]
NEW_COLUMNS = {
    "audit_log": [("actor_role", "VARCHAR(20)")],
    "review_record": [("ai_suggestion", "TEXT"),
                      ("ai_acceptance", "VARCHAR(20)"),
                      ("ai_modify_note", "TEXT")],
}
NEW_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS sys_user (
    id INTEGER PRIMARY KEY,
    username VARCHAR(30) NOT NULL UNIQUE,
    password_hash VARCHAR(200) NOT NULL,
    display_name VARCHAR(50) NOT NULL,
    role VARCHAR(20) NOT NULL,
    dept VARCHAR(50),
    created_at DATETIME
)
"""

# 演示账号（密码 123456，仅演示环境；生产环境部署后必须修改）
DEMO_USERS = [
    ("officer01", "客户一", "OFFICER", "对公一部"),
    ("risk01", "风控一", "RISK", "风险管理部"),
    ("approver01", "审批一", "APPROVER", "授信审批部"),
    ("admin01", "管理员", "ADMIN", "科技运维部"),
]

with app.app_context():
    changed = []
    for table, cols in NEW_COLUMNS.items():
        for col, typ in cols:
            try:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {typ}"))
                changed.append(f"{table}.{col}")
            except Exception:
                pass  # 列已存在则跳过（脚本可重复执行）
    db.session.execute(text(NEW_TABLE_SQL))

    # 建表后灌入演示账号（已存在的不动）
    from models import User
    from werkzeug.security import generate_password_hash
    for username, name, role, dept in DEMO_USERS:
        exists = User.query.filter_by(username=username).first()
        if not exists:
            db.session.add(User(username=username, display_name=name, role=role,
                                dept=dept,
                                password_hash=generate_password_hash("123456")))
    db.session.commit()
    print("✅ 升级完成：" + ("、".join(changed) if changed else "无字段变更（可能已升级过）"))
    print("   已确认 sys_user 表存在，演示账号 4 个（密码 123456）")
