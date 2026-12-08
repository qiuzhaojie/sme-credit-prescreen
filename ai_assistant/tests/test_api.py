# -*- coding: utf-8 -*-
"""
Mock API 与页面嵌入的测试。

重点验证三件事：
  1. 接口结构统一（code / msg / data），失败也有明确错误码；
  2. 页面能正常渲染出"助手建议"入口，数据确实来自接口；
  3. 接口输出同样受红线约束（不含决策类字段）。
"""
import pytest

from app import app as flask_app
from models import CreditApplication

APP1 = "SQ20261020-003"
FORBIDDEN = ("credit_pass", "risk_conclusion", "suggest_amount", "reviewer_signoff")


@pytest.fixture
def client(seeded):
    """接口测试统一以管理员账号登录（智能助手全员可用）。"""
    c = flask_app.test_client()
    c.post("/login", data={"username": "admin01", "password": "123456"})
    return c


def unwrap(rv):
    """拆开统一响应结构，断言用。"""
    body = rv.get_json()
    assert body["code"] == 0 and body["msg"] == "ok"
    return body["data"]


# ---------------- 一、场景与工具清单 ----------------
def test_scenarios_endpoint(client):
    data = unwrap(client.get("/api/agent/scenarios"))
    assert {a["id"] for a in data["agents"]} == {"credit_assistant", "policy_qa", "risk_assistant"}
    assert len(data["tools"]) == 5
    for a in data["agents"]:
        assert a["description"] and a["boundary"] and a["allowed_tools"]


# ---------------- 二、对话接口 ----------------
def test_chat_success(client):
    data = unwrap(client.post("/api/agent/chat", json={
        "agent_id": "credit_assistant", "question": f"{APP1} 的金额是多少", "app_no": APP1}))
    assert "150" in data["answer"]
    assert data["tools_used"][0]["tool"] == "get_application"
    assert data["confidence"] >= 0.8


def test_chat_accepts_form_post(client):
    """同时支持表单提交，方便用 curl 演示。"""
    data = unwrap(client.post("/api/agent/chat", data={
        "agent_id": "policy_qa", "question": "抵押率最高能到多少"}))
    assert data["evidence"][0]["id"] == "KB-03"


def test_chat_blocks_decision_question(client):
    data = unwrap(client.post("/api/agent/chat", json={
        "agent_id": "credit_assistant", "question": f"{APP1} 能不能批", "app_no": APP1}))
    assert data["blocked"] is True
    assert data["tools_used"] == []


def test_chat_missing_question(client):
    rv = client.post("/api/agent/chat", json={"agent_id": "credit_assistant"})
    assert rv.status_code == 400
    assert rv.get_json()["code"] == 4001


def test_chat_unknown_agent(client):
    rv = client.post("/api/agent/chat", json={"agent_id": "nope", "question": "你好"})
    assert rv.status_code == 404
    assert rv.get_json()["code"] == 4004


# ---------------- 三、申请一键建议 ----------------
def test_assist_endpoint(client):
    data = unwrap(client.get(f"/api/agent/applications/{APP1}/assist"))
    tools = [t["tool"] for t in data["tools_used"]]
    assert "get_risk_review" in tools
    assert "65.0" in data["answer"]          # 材料完整性
    assert data["human_review_items"]        # 至少要带事件提示


def test_assist_unknown_application_degrades(client):
    """查不到申请不能 500，要给出可读的降级说明。"""
    data = unwrap(client.get("/api/agent/applications/SQ20200101-999/assist"))
    assert "没能取到数据" in data["answer"]
    assert data["confidence_level"] == "low"


# ---------------- 四、知识库接口 ----------------
def test_kb_search(client):
    data = unwrap(client.get("/api/agent/kb/search?q=抵押率"))
    assert data["found"] is True and data["results"][0]["id"] == "KB-03"


def test_kb_search_requires_q(client):
    rv = client.get("/api/agent/kb/search")
    assert rv.status_code == 400 and rv.get_json()["code"] == 4001


def test_kb_stats(client):
    data = unwrap(client.get("/api/agent/kb/stats"))
    assert data["count"] == 14
    assert data["version"] == "P-DXD-2026Q3"


# ---------------- 五、红线 ----------------
def test_api_output_has_no_forbidden_fields(client):
    data = unwrap(client.post("/api/agent/chat", json={
        "agent_id": "credit_assistant", "question": "这笔申请的风险情况怎么样", "app_no": APP1}))

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                assert k not in FORBIDDEN
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)


# ---------------- 六、页面嵌入 ----------------
def test_detail_page_has_assistant_card(seeded, client):
    app_id = CreditApplication.query.filter_by(app_no=APP1).first().id
    html = client.get(f"/applications/{app_id}").get_data(as_text=True)
    assert "助手建议" in html
    assert "askAssistant" in html and "agent.js" in html


def test_assistant_page_renders(seeded, client):
    html = client.get("/assistant").get_data(as_text=True)
    assert "三个场景" in html
    assert "授信助手" in html and "政策问答助手" in html
    assert APP1 in html          # 申请下拉里能选到具体申请
