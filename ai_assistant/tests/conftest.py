# -*- coding: utf-8 -*-
"""
智能助手模块测试公共准备。

这个文件会在所有测试模块之前被 pytest 加载，所以适合做两件事：
  1. 把数据库指向临时 SQLite（必须在 import app 之前执行，避免污染业务库）；
  2. 提供 seeded fixture：一家企业 + 两笔申请 + 7 类材料，覆盖"材料不全"的场景。
"""
import os
import tempfile

os.environ["CREDIT_PREP_DB_URI"] = "sqlite:///" + os.path.join(
    tempfile.mkdtemp(), "test_ai.db").replace("\\", "/")

import pytest

from app import app as flask_app
from app import db
from models import ApplicationMaterial, CreditApplication, Enterprise, User
from auth import ROLE_OFFICER, ROLE_RISK, ROLE_APPROVER, ROLE_ADMIN

APP1 = "SQ20261020-003"   # 联芯科技：150 万 / 24 月 / 材料 65%
APP2 = "SQ20261021-001"   # 绿源纺织：480 万 / 36 月 / 材料不全


def seed_users():
    """四个角色演示账号，密码统一 123456（接口/页面测试都走真实登录）。"""
    for username, name, role in (("officer01", "客户一", ROLE_OFFICER),
                                 ("risk01", "风控一", ROLE_RISK),
                                 ("approver01", "审批一", ROLE_APPROVER),
                                 ("admin01", "管理员", ROLE_ADMIN)):
        u = User(username=username, display_name=name, role=role)
        u.set_password("123456")
        db.session.add(u)


@pytest.fixture
def seeded():
    """每个用例一套干净数据（用例跑完自动丢弃）。"""
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        db.drop_all()
        db.create_all()
        seed_users()

        ent1 = Enterprise(ent_name="杭州联芯科技有限公司", credit_code="91330100MA2TEST001",
                          legal_rep_name="张伟", industry="软件和信息技术服务业")
        ent2 = Enterprise(ent_name="桐庐绿源纺织有限公司", credit_code="91330100MA2TEST002",
                          legal_rep_name="王强", industry="纺织业")
        db.session.add_all([ent1, ent2])
        db.session.commit()

        app1 = CreditApplication(app_no=APP1, enterprise_id=ent1.id, product_code="CREDIT_LOAN",
                                 apply_amount=150, apply_term_months=24,
                                 purpose="流动资金周转", status="SUBMITTED")
        app2 = CreditApplication(app_no=APP2, enterprise_id=ent2.id, product_code="CREDIT_LOAN",
                                 apply_amount=480, apply_term_months=36,
                                 purpose="收购季备货", status="MANUAL_REVIEW")
        db.session.add_all([app1, app2])
        db.session.commit()

        # 7 类材料：6 类 OK + 1 类待补正；缺 公司章程 / 经营场所证明 / 其他补充材料
        status = {"营业执照": "OK", "法人身份证": "OK", "近3年财务报表": "OK",
                  "纳税申报表": "WARN", "银行流水": "OK", "购销合同": "OK", "征信授权书": "OK"}
        for mtype, st in status.items():
            db.session.add(ApplicationMaterial(application_id=app1.id, material_type=mtype,
                                               file_name=f"{mtype}.pdf", check_status=st))
        db.session.commit()

        yield {"app1": APP1, "app2": APP2, "app1_id": app1.id, "app2_id": app2.id}
        db.session.remove()
