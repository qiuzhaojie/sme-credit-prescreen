# -*- coding: utf-8 -*-
"""
自动化测试：覆盖「完整主流程」与「非法输入 / 非法流转 / 角色权限」。

为什么要有这个文件：
  之前只有 test_records.md 是手工点页面的记录，换台机器就不好复现。
  这里用 pytest + Flask 自带的测试客户端，把关键链路固化成可一键运行的用例。

怎么跑：
  pip install pytest
  pytest tests/test_flow.py -v

注意：测试会用一个临时的 SQLite 库（通过环境变量指定），
      不会动你正在用的 MySQL / SQLite 业务数据。
"""
import os
import tempfile

# 关键：必须在 import app 之前设好环境变量，
# 让测试连到一个临时 SQLite 库，避免污染真实数据。
os.environ["CREDIT_PREP_DB_URI"] = "sqlite:///" + os.path.join(
    tempfile.mkdtemp(), "test.db").replace("\\", "/")

import pytest

from app import app as flask_app
from app import db
from models import Enterprise, CreditApplication, ReviewRecord, AuditLog, User
from auth import ROLE_OFFICER, ROLE_RISK, ROLE_APPROVER, ROLE_ADMIN


@pytest.fixture
def client():
    """每个用例都用一套干净的数据库，预置测试企业 + 四个角色账号。"""
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        db.drop_all()
        db.create_all()
        ent = Enterprise(ent_name="测试科技有限公司",
                         credit_code="91330100MA2TEST001",
                         legal_rep_name="张三",
                         industry="制造业")
        db.session.add(ent)
        # 四个角色账号，密码统一 123456
        for username, name, role in (("officer01", "客户一", ROLE_OFFICER),
                                     ("risk01", "风控一", ROLE_RISK),
                                     ("approver01", "审批一", ROLE_APPROVER),
                                     ("admin01", "管理员", ROLE_ADMIN)):
            u = User(username=username, display_name=name, role=role)
            u.set_password("123456")
            db.session.add(u)
        db.session.commit()
        yield flask_app.test_client()
        db.session.remove()


def login(client, username, password="123456"):
    """辅助函数：以指定账号登录（保持会话）。"""
    return client.post("/login", data={"username": username, "password": password},
                       follow_redirects=True)


def new_application(client, ent_id=1, amount=100, term=12):
    """辅助函数：以客户经理身份在新建申请页提交一次表单。"""
    login(client, "officer01")
    return client.post("/applications/new", data={
        "enterprise_id": ent_id,
        "apply_amount": amount,
        "apply_term_months": term,
        "purpose": "流动资金周转",
    }, follow_redirects=True)


def start_ai(client, aid):
    """辅助函数：以风控专员身份启动 AI 预审。"""
    login(client, "risk01")
    return client.post(f"/applications/{aid}/start-ai", follow_redirects=True)


def to_review(client, aid):
    """辅助函数：以风控专员身份推进到待人工复核。"""
    login(client, "risk01")
    return client.post(f"/applications/{aid}/to-review", follow_redirects=True)


def submit_review(client, aid, conclusion="APPROVE",
                  ai_acceptance="ACCEPTED", ai_modify_note=""):
    """辅助函数：以审批人身份在人工复核页提交一次结论。"""
    login(client, "approver01")
    return client.post(f"/applications/{aid}/review", data={
        "conclusion": conclusion,
        "opinion": "风险控制措施到位，同意本次授信申请",
        "ai_acceptance": ai_acceptance,
        "ai_modify_note": ai_modify_note,
    }, follow_redirects=True)


# ==================== 一、登录与权限 ====================
def test_login_success_and_logout(client):
    """正确账号密码可登录，登出后回到登录页"""
    rv = login(client, "officer01")
    assert "欢迎回来" in rv.get_data(as_text=True), "登录成功应有欢迎提示"
    rv = client.get("/logout", follow_redirects=True)
    rv = client.get("/applications", follow_redirects=False)
    assert rv.status_code == 302, "登出后访问业务页应跳转登录页"


def test_login_wrong_password_rejected(client):
    """密码错误不能登录"""
    rv = login(client, "officer01", password="wrong")
    assert "账号或密码不正确" in rv.get_data(as_text=True)
    assert client.get("/applications").status_code == 302, "未登录不能进业务页"


def test_officer_cannot_start_ai(client):
    """越权校验：客户经理无权启动 AI 预审（服务端拦截 + 留痕）"""
    new_application(client)
    aid = CreditApplication.query.first().id
    login(client, "officer01")
    client.post(f"/applications/{aid}/start-ai", follow_redirects=True)
    assert db.session.get(CreditApplication, aid).status == "SUBMITTED", "越权操作不应改变状态"
    assert AuditLog.query.filter_by(action="PERMISSION_DENIED").count() == 1, "越权尝试必须留痕"


def test_risk_cannot_submit_review(client):
    """越权校验：风控专员无权签署复核结论，管理员同样无权（审批责任落到人）"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)
    to_review(client, app_obj.id)
    login(client, "risk01")
    client.post(f"/applications/{app_obj.id}/review", data={
        "conclusion": "APPROVE", "opinion": "风控直接签署结论试试看",
        "ai_acceptance": "ACCEPTED"}, follow_redirects=True)
    assert db.session.get(CreditApplication, app_obj.id).status == "MANUAL_REVIEW", "越权复核不应改变状态"
    assert ReviewRecord.query.count() == 0, "越权复核不应产生复核记录"


# ==================== 二、完整主流程闭环 ====================
def test_full_main_flow(client):
    """新建申请 → AI 预审 → 推进待复核 → 人工复核通过 → 已通过"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    assert app_obj.status == "SUBMITTED", "新建后应处于『已提交』"

    start_ai(client, app_obj.id)
    assert db.session.get(CreditApplication, app_obj.id).status == "AI_DONE", "AI 预审后应处于『AI预审完成』"

    to_review(client, app_obj.id)
    assert db.session.get(CreditApplication, app_obj.id).status == "MANUAL_REVIEW", "点『进入人工复核』后应推进到『待人工复核』"

    submit_review(client, app_obj.id, "APPROVE")
    assert db.session.get(CreditApplication, app_obj.id).status == "APPROVED", "复核通过后应处于『已通过』"
    assert ReviewRecord.query.filter_by(application_id=app_obj.id).count() == 1, "应落库 1 条复核记录"


def test_main_flow_reject(client):
    """主流程的另一条分支：复核结论为拒绝时走到 REJECTED"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)
    to_review(client, app_obj.id)
    submit_review(client, app_obj.id, "REJECT")
    assert db.session.get(CreditApplication, app_obj.id).status == "REJECTED"


def test_ai_failure_degrade(client):
    """AI 服务失败时降级：状态回退到 SUBMITTED，不卡死在中间状态"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    login(client, "risk01")
    client.post(f"/applications/{app_obj.id}/start-ai?mode=fail", follow_redirects=True)
    assert db.session.get(CreditApplication, app_obj.id).status == "SUBMITTED", "AI 失败应回退到『已提交』可重试"


# ==================== 三、非法输入（服务端校验） ====================
@pytest.mark.parametrize("bad_amount", [-100, 0, 49, 501, "abc", ""])
def test_invalid_amount_rejected(client, bad_amount):
    """负金额 / 0 金额 / 超范围 / 非数字，一律不允许入库"""
    new_application(client, amount=bad_amount)
    assert CreditApplication.query.count() == 0, f"金额 {bad_amount} 不应写入数据库"


@pytest.mark.parametrize("bad_term", [0, -6, 120, "abc", ""])
def test_invalid_term_rejected(client, bad_term):
    """0 个月 / 负期限 / 超范围 / 非数字，一律不允许入库"""
    new_application(client, term=bad_term)
    assert CreditApplication.query.count() == 0, f"期限 {bad_term} 不应写入数据库"


def test_valid_boundary_accepted(client):
    """边界值 50 万、1 个月应当被接受"""
    new_application(client, amount=50, term=1)
    assert CreditApplication.query.count() == 1


# ==================== 四、非法流转与越权流转拦截 ====================
def test_illegal_transition_blocked_and_logged(client):
    """终态申请倒流回 AI 预审中：状态不变 + 写入 BLOCKED 审计日志"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)
    to_review(client, app_obj.id)
    submit_review(client, app_obj.id, "APPROVE")

    client.post(f"/applications/{app_obj.id}/illegal-demo",
                data={"target": "AI_REVIEWING"})

    assert db.session.get(CreditApplication, app_obj.id).status == "APPROVED", "非法流转被拦截后状态必须保持不变"
    assert AuditLog.query.filter_by(action="BLOCKED").count() == 1, "拦截动作必须写入审计日志"


def test_role_guard_on_transition_blocked(client):
    """合法流转但角色不对：审批人想把「需补件」重新提交（该动作属于客户经理），应被角色校验拦截"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)
    to_review(client, app_obj.id)
    submit_review(client, app_obj.id, "NEED_MORE")     # 状态变为 NEED_MORE

    login(client, "approver01")
    client.post(f"/applications/{app_obj.id}/illegal-demo",
                data={"target": "SUBMITTED"})          # 补件重新提交属于客户经理的动作
    assert db.session.get(CreditApplication, app_obj.id).status == "NEED_MORE", "角色越权的流转不应生效"
    assert AuditLog.query.filter_by(action="BLOCKED").count() == 1, "越权流转必须留痕"


def test_review_guard_on_wrong_status(client):
    """回归用例：不处于『待人工复核』就提交复核结论，应被守卫拒绝"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)   # 停在 AI_DONE，未推进

    submit_review(client, app_obj.id, "APPROVE")

    assert db.session.get(CreditApplication, app_obj.id).status == "AI_DONE", "状态不应因非法复核而改变"
    assert ReviewRecord.query.count() == 0, "不应产生复核记录（防止终态申请数据污染）"


def test_review_opinion_too_short_rejected(client):
    """复核意见少于 5 个字应被拒绝，保证结论可追溯"""
    new_application(client)
    app_obj = CreditApplication.query.first()
    start_ai(client, app_obj.id)
    to_review(client, app_obj.id)

    login(client, "approver01")
    client.post(f"/applications/{app_obj.id}/review", data={
        "conclusion": "APPROVE",
        "opinion": "同意",
        "ai_acceptance": "ACCEPTED",
    }, follow_redirects=True)

    assert ReviewRecord.query.count() == 0
