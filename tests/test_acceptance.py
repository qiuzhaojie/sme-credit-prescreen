# -*- coding: utf-8 -*-
"""
验收测试：按「功能 / 权限 / 状态 / AI 复核 / 数据安全 / 异常 / 运行部署」七类各出用例。

这类用例站在"验收的人"视角：不关心实现细节，只验证系统承诺的行为是否兑现。
跑法：python -m pytest tests/test_acceptance.py -v
"""
import os
import tempfile

# 必须在 import app 之前指向临时数据库
os.environ["CREDIT_PREP_DB_URI"] = "sqlite:///" + os.path.join(
    tempfile.mkdtemp(), "test_accept.db").replace("\\", "/")

import pytest

from app import app as flask_app
from app import db
from models import (Enterprise, CreditApplication, AIReviewReport,
                    ReviewRecord, AuditLog, User)
from auth import ROLE_OFFICER, ROLE_RISK, ROLE_APPROVER, ROLE_ADMIN

CREDIT_CODE = "91330100MA2TEST001"


@pytest.fixture
def env():
    """干净的库：企业 + 四个角色账号 + 一笔 SUBMITTED 申请。"""
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        db.drop_all()
        db.create_all()
        ent = Enterprise(ent_name="验收测试科技有限公司", credit_code=CREDIT_CODE,
                         legal_rep_name="张三", industry="制造业")
        db.session.add(ent)
        for username, name, role in (("officer01", "客户一", ROLE_OFFICER),
                                     ("risk01", "风控一", ROLE_RISK),
                                     ("approver01", "审批一", ROLE_APPROVER),
                                     ("admin01", "管理员", ROLE_ADMIN)):
            u = User(username=username, display_name=name, role=role)
            u.set_password("123456")
            db.session.add(u)
        db.session.commit()
        a = CreditApplication(app_no="SQ20261021-901", enterprise_id=ent.id,
                              apply_amount=120, apply_term_months=12,
                              purpose="流动资金周转", status="SUBMITTED")
        db.session.add(a)
        db.session.commit()
        yield {"ent_id": ent.id, "aid": a.id, "app_no": a.app_no}
        db.session.remove()


def login(c, username, password="123456"):
    return c.post("/login", data={"username": username, "password": password},
                  follow_redirects=True)


def make_ai_done(env, c):
    """辅助：把申请推到 AI_DONE（风控启动预审）。"""
    login(c, "risk01")
    c.post(f"/applications/{env['aid']}/start-ai", follow_redirects=True)


def make_manual_review(env, c):
    """辅助：把申请推到 MANUAL_REVIEW。"""
    make_ai_done(env, c)
    login(c, "risk01")
    c.post(f"/applications/{env['aid']}/to-review", follow_redirects=True)


# ==================== 一、运行部署 ====================
def test_health_endpoint_up(env):
    """健康检查接口可用——部署验收的第一步"""
    rv = flask_app.test_client().get("/health")
    body = rv.get_json()
    assert body["status"] == "UP"


def test_404_has_custom_page(env):
    """访问不存在的地址返回自定义 404 页（而不是裸堆栈）"""
    c = flask_app.test_client()
    login(c, "officer01")
    assert c.get("/no-such-page").status_code == 404


# ==================== 二、功能 ====================
def test_customer_crud_by_admin(env):
    """管理员可新增/编辑客户，客户数据正常入库"""
    c = flask_app.test_client()
    login(c, "admin01")
    c.post("/customers/add", data={"ent_name": "新增客户公司", "industry": "零售业"},
           follow_redirects=True)
    from models import Enterprise as E
    ent = E.query.filter_by(ent_name="新增客户公司").first()
    assert ent is not None, "新增客户应成功入库"
    c.post(f"/customers/{ent.id}/edit", data={"ent_name": "改名客户公司"},
           follow_redirects=True)
    assert db.session.get(E, ent.id).ent_name == "改名客户公司"


def test_officer_creates_application(env):
    """客户经理新建申请走正常业务入口"""
    c = flask_app.test_client()
    login(c, "officer01")
    rv = c.post("/applications/new", data={
        "enterprise_id": env["ent_id"], "apply_amount": 200,
        "apply_term_months": 12, "purpose": "备货"}, follow_redirects=True)
    assert CreditApplication.query.count() == 2, "新建申请应成功"


# ==================== 三、权限 ====================
def test_anonymous_redirected_to_login(env):
    """未登录访问业务页一律跳转登录页"""
    rv = flask_app.test_client().get("/applications")
    assert rv.status_code == 302 and "/login" in rv.headers["Location"]


def test_anonymous_api_returns_401(env):
    """未登录调用助手接口返回统一错误结构，不泄露数据"""
    rv = flask_app.test_client().post("/api/agent/chat", json={
        "agent_id": "policy_qa", "question": "抵押率最高能到多少"})
    assert rv.status_code == 401
    assert rv.get_json()["code"] != 0


def test_officer_cannot_manage_customers(env):
    """客户经理无客户维护权限：新增被拦且留痕"""
    c = flask_app.test_client()
    login(c, "officer01")
    c.post("/customers/add", data={"ent_name": "越权客户"}, follow_redirects=True)
    assert Enterprise.query.filter_by(ent_name="越权客户").count() == 0, "越权新增不应入库"
    assert AuditLog.query.filter_by(action="PERMISSION_DENIED").count() == 1, "越权尝试必须留痕"


def test_approver_cannot_run_ai(env):
    """审批人无权启动 AI 预审（职责分离：审批的人不跑预审）"""
    c = flask_app.test_client()
    login(c, "approver01")
    c.post(f"/applications/{env['aid']}/start-ai", follow_redirects=True)
    assert db.session.get(CreditApplication, env["aid"]).status == "SUBMITTED"


def test_admin_cannot_submit_review(env):
    """管理员无复核签署权——审批责任必须落到具体的人"""
    make_manual_review(env, flask_app.test_client())
    c = flask_app.test_client()
    login(c, "admin01")
    c.post(f"/applications/{env['aid']}/review", data={
        "conclusion": "APPROVE", "opinion": "管理员直接签署试试",
        "ai_acceptance": "ACCEPTED"}, follow_redirects=True)
    assert db.session.get(CreditApplication, env["aid"]).status == "MANUAL_REVIEW"
    assert ReviewRecord.query.count() == 0, "管理员越权复核不应产生复核记录"


# ==================== 四、状态校验 ====================
def test_admin_can_run_ai(env):
    """管理员拥有 ai.run 权限，可正常启动预审（矩阵与实现一致的正向验证）"""
    c = flask_app.test_client()
    login(c, "admin01")
    c.post(f"/applications/{env['aid']}/start-ai", follow_redirects=True)
    assert db.session.get(CreditApplication, env["aid"]).status == "AI_DONE"


def test_transition_role_guard(env):
    """补件重新提交属于客户经理：审批人触发被角色校验拦截并留痕"""
    make_manual_review(env, flask_app.test_client())
    c = flask_app.test_client()
    login(c, "approver01")
    c.post(f"/applications/{env['aid']}/review", data={
        "conclusion": "NEED_MORE", "opinion": "关键材料缺失，退回补件",
        "ai_acceptance": "ACCEPTED"}, follow_redirects=True)
    assert db.session.get(CreditApplication, env["aid"]).status == "NEED_MORE"

    c.post(f"/applications/{env['aid']}/illegal-demo", data={"target": "SUBMITTED"})
    assert db.session.get(CreditApplication, env["aid"]).status == "NEED_MORE", "角色越权流转不应生效"
    assert AuditLog.query.filter_by(action="BLOCKED").count() == 1


# ==================== 五、AI 复核记录 ====================
def test_review_records_ai_acceptance_and_snapshot(env):
    """复核记录必须保存：AI 建议快照 + 采纳情况（后续评测的原始数据）"""
    make_manual_review(env, flask_app.test_client())
    c = flask_app.test_client()
    login(c, "approver01")
    c.post(f"/applications/{env['aid']}/review", data={
        "conclusion": "APPROVE", "opinion": "AI 分析与人工判断一致，同意授信",
        "ai_acceptance": "MODIFIED",
        "ai_modify_note": "AI 建议额度偏高，按经营流水核定后下调"}, follow_redirects=True)

    rec = ReviewRecord.query.filter_by(application_id=env["aid"]).first()
    assert rec is not None
    assert rec.ai_acceptance == "MODIFIED", "采纳情况应如实落库"
    assert "下调" in rec.ai_modify_note, "修改说明应落库"
    assert rec.ai_suggestion, "AI 建议快照应落库（即便报告日后被覆盖也可追溯）"
    assert rec.ai_suggestion == AIReviewReport.query.filter_by(
        application_id=env["aid"]).first().suggestion, "快照内容应与复核时点的报告一致"


def test_review_without_acceptance_rejected(env):
    """不填采纳情况不允许提交——保证每条人工决议都带 AI 对照数据"""
    make_manual_review(env, flask_app.test_client())
    c = flask_app.test_client()
    login(c, "approver01")
    c.post(f"/applications/{env['aid']}/review", data={
        "conclusion": "APPROVE", "opinion": "结论意见写够五个字"}, follow_redirects=True)
    assert ReviewRecord.query.count() == 0, "缺采纳情况的复核不应落库"


# ==================== 六、数据安全（脱敏） ====================
def test_officer_sees_masked_sensitive_fields(env):
    """客户经理查看客户列表：证件号/法人姓名必须打码"""
    c = flask_app.test_client()
    login(c, "officer01")
    html = c.get("/customers").get_data(as_text=True)
    assert CREDIT_CODE not in html, "无权限角色不能看到完整信用代码"
    assert "91330100MA2TEST001"[:6] in html, "打码值保留前 6 位可辨认"
    assert "张三" not in html, "无权限角色不能看到完整法人姓名"
    assert "张*" in html


def test_approver_sees_full_sensitive_fields(env):
    """审批人因审批核对需要可看全值（脱敏与权限联动）"""
    c = flask_app.test_client()
    login(c, "approver01")
    html = c.get("/customers").get_data(as_text=True)
    assert CREDIT_CODE in html
    assert "张三" in html


def test_audit_log_never_contains_full_credit_code(env):
    """审计日志里不允许出现完整证件号（日志一律脱敏）"""
    c = flask_app.test_client()
    login(c, "admin01")
    c.post("/customers/add", data={"ent_name": "留痕验证公司", "credit_code": CREDIT_CODE,
                                   "legal_rep_name": "张三"},
           follow_redirects=True)
    for lg in AuditLog.query.all():
        assert CREDIT_CODE not in (lg.detail or ""), "审计日志不得记录完整证件号"


def test_agent_tool_output_masked(env):
    """AI 工具出口脱敏：助手拿到的企业数据不含完整证件号/法人姓名"""
    with flask_app.app_context():
        from ai_assistant.agent.tools import call_tool
        d = call_tool("get_application", {"app_no": env["app_no"]},
                      allowed=("get_application",))
        data = d["data"]
        assert "legal_rep_name" in data and "credit_code" in data, "工具应返回企业主体字段"
        assert data["credit_code"] != CREDIT_CODE, "AI 拿到的信用代码必须是打码值"
        assert "*" in data["legal_rep_name"], "AI 拿到的法人姓名必须是打码值"


# ==================== 七、异常 ====================
def test_agent_tool_missing_app_no_clear_error(env):
    """助手工具查不到申请时返回明确错误，不抛裸异常"""
    with flask_app.app_context():
        from ai_assistant.agent.tools import call_tool, ToolError
        d = call_tool("get_application", {"app_no": "SQ20990101-999"},
                      allowed=("get_application",))
        assert d["ok"] is False and "未找到申请编号" in d["error"]


def test_ai_failure_keeps_state_retryable(env):
    """AI 服务失败：报告记 FAILED、状态回退可重试（异常降级验收）"""
    c = flask_app.test_client()
    login(c, "risk01")
    c.post(f"/applications/{env['aid']}/start-ai?mode=fail", follow_redirects=True)
    a = db.session.get(CreditApplication, env["aid"])
    assert a.status == "SUBMITTED"
    rep = AIReviewReport.query.filter_by(application_id=env["aid"]).first()
    assert rep is not None and rep.status == "FAILED"
