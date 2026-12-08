# -*- coding: utf-8 -*-
"""
Agent 的 Mock API。

为什么单独做成 API 而不是直接在页面里调 Python：
  做成 HTTP 接口后，
  页面、脚本、以后的外部系统都通过同一套协议访问，替换实现不影响调用方。

统一响应结构（仿常见企业接口）：
    成功  {"code": 0,    "msg": "ok",  "data": {...}}
    失败  {"code": 4001, "msg": "原因", "data": null}

接口清单：
    GET  /api/agent/scenarios                     场景与工具清单
    POST /api/agent/chat                          对话（agent_id / question / app_no）
    GET  /api/agent/applications/<app_no>/assist  针对某笔申请的一键建议
    GET  /api/agent/kb/search?q=...               知识库检索
    GET  /api/agent/kb/stats                      知识库概况
"""
from flask import Blueprint, jsonify, request

from . import kb_retriever
from .agent import AgentError, get_agent, list_agents, list_tools

agent_api = Blueprint("agent_api", __name__, url_prefix="/api/agent")

# 错误码：4xxx 调用方问题，5xxx 服务端问题
ERR_BAD_PARAM = 4001
ERR_NO_AGENT = 4004
ERR_INTERNAL = 5001


def _ok(data):
    return jsonify({"code": 0, "msg": "ok", "data": data})


def _err(code, msg, http_status=400):
    return jsonify({"code": code, "msg": msg, "data": None}), http_status


def _payload():
    """同时支持 JSON 与表单提交，方便页面和 curl 调用。"""
    return request.get_json(silent=True) or request.form.to_dict() or {}


@agent_api.get("/scenarios")
def scenarios():
    """场景清单：页面的下拉框、演示用的接口说明都取这里。"""
    return _ok({"agents": list_agents(), "tools": list_tools()})


@agent_api.post("/chat")
def chat():
    """核心对话接口。"""
    body = _payload()
    agent_id = (body.get("agent_id") or "credit_assistant").strip()
    question = (body.get("question") or "").strip()
    app_no = (body.get("app_no") or "").strip() or None

    if not question:
        return _err(ERR_BAD_PARAM, "question 不能为空")

    try:
        agent = get_agent(agent_id)
    except AgentError as exc:
        return _err(ERR_NO_AGENT, str(exc), 404)

    try:
        result = agent.run(question, context={"app_no": app_no} if app_no else {})
    except AgentError as exc:              # 空问题、红线触发
        return _err(ERR_INTERNAL, str(exc), 500)
    except Exception as exc:                # 兜底：接口不能把异常直接抛给页面
        return _err(ERR_INTERNAL, f"助手运行时出错：{type(exc).__name__}: {exc}", 500)

    return _ok(result)


@agent_api.get("/applications/<app_no>/assist")
def assist(app_no):
    """
    针对某笔申请的一键建议（申请详情页的"助手建议"卡片用）。

    默认问材料与风险，等价于客户经理点一下"帮我看看这笔申请"。
    """
    agent_id = request.args.get("agent_id", "credit_assistant")
    question = request.args.get("question") or "这笔申请的材料和风险情况怎么样"

    try:
        agent = get_agent(agent_id)
    except AgentError as exc:
        return _err(ERR_NO_AGENT, str(exc), 404)

    result = agent.run(question, context={"app_no": app_no})
    return _ok(result)


@agent_api.get("/kb/search")
def kb_search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return _err(ERR_BAD_PARAM, "q 不能为空")
    top_k = request.args.get("top_k", 3, type=int)
    return _ok(kb_retriever.search(q, top_k=top_k))


@agent_api.get("/kb/stats")
def kb_stats():
    return _ok(kb_retriever.stats())
