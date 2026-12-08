# -*- coding: utf-8 -*-
"""
配置文件：管理数据库连接等全局配置。

【数据库切换说明】
项目使用 SQLAlchemy ORM，默认用 SQLite（零配置、开箱即跑）。
要切换到 MySQL，不需要改代码，只需设置一个环境变量：
    CREDIT_PREP_DB_URI=mysql+pymysql://root:密码@localhost:3306/credit_prep?charset=utf8mb4
同时需要先执行 sql/mysql_init.sql 建库，并 pip install pymysql。
模型代码完全不用改——这就是用 ORM 的好处；密码放在环境变量里也不会进源码。
"""

import os
import secrets


class Config:
    # 数据库连接地址：优先读环境变量，没设就用 SQLite 默认值
    #   默认：SQLite（项目目录下生成 credit_prep.db 文件，谁都能跑）
    #   切 MySQL（PowerShell）：
    #     $env:CREDIT_PREP_DB_URI="mysql+pymysql://root:你的密码@localhost:3306/credit_prep?charset=utf8mb4"
    #   恢复 SQLite：Remove-Item Env:CREDIT_PREP_DB_URI
    # 注意：Flask-SQLAlchemy 3.x 要求配置键必须是 SQLALCHEMY_DATABASE_URI
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "CREDIT_PREP_DB_URI",
        "sqlite:///credit_prep.db",   # 没设环境变量时的默认值
    )

    # Flask 会话加密用的密钥：优先读环境变量 SECRET_KEY。
    # 未设置时自动生成一个随机值（源码中不含任何固定密钥，公开仓库也不会泄露）。
    # 注意：随机值每次启动都会变，重启服务后需要重新登录，本地演示无影响；
    # 生产环境请通过环境变量注入固定随机值，生成方式见 README 第三节密钥管理。
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

    # AI Mock 开关：当前 AI 能力用模拟数据，接入真实模型 API 时关闭
    AI_MOCK_MODE = True
