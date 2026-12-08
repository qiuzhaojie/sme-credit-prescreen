# -*- coding: utf-8 -*-
"""
三个场景助手的定义与注册。

共 2 个完整场景 + 1 个轻量场景：
  - 授信助手（深）：客户经理视角，能查申请、查材料、跑风险预审、查政策；
  - 政策问答助手（深）：只读知识库，回答必须带出处，没收录就拒答；
  - 风控预审助手（简）：只读预审结果 + 人工确认入口，不单独跑对话式推理。

每个场景的"边界"写在 allowed_tools 里，不是靠提示词要求模型别乱查：
政策问答助手根本没有查业务数据的工具，想越界也调不到。
"""
from .runtime import AgentError, BaseAgent


class CreditAssistant(BaseAgent):
    """场景一：客户经理的授信助手。"""

    id = "credit_assistant"
    name = "授信助手"
    description = "面向客户经理：查申请进度与金额、看材料缺件、取风险预审结果、问政策依据"
    allowed_tools = ("get_application", "get_materials", "get_risk_review", "search_policy")
    boundary = "只提供资料梳理与风险提示；是否准入、批多少，由人工复核决定"


class PolicyQAAgent(BaseAgent):
    """场景二：政策问答助手（只读知识库）。"""

    id = "policy_qa"
    name = "政策问答助手"
    description = "只读知识库：信贷产品政策、行业准入、材料规则、流程时效与复核规则"
    allowed_tools = ("search_policy", "get_policy_entry")
    boundary = "仅引用知识库条目并标出处；知识库未收录则明确说不知道，不编造"


class RiskReviewAssistant(BaseAgent):
    """场景三：风控预审助手（简版）。"""

    id = "risk_assistant"
    name = "风控预审助手"
    description = "面向风控岗：读取风险预审 Workflow 的结果（完整性、信号、置信度）并列出待人工确认事项"
    allowed_tools = ("get_risk_review", "search_policy")
    boundary = "只转述 Workflow 的确定性结果，不给综合风险结论，不做跨申请比较"


AGENTS = {cls.id: cls for cls in (CreditAssistant, PolicyQAAgent, RiskReviewAssistant)}


def get_agent(agent_id):
    """按 id 取一个助手实例（页面路由用）。"""
    if agent_id not in AGENTS:
        raise AgentError(f"未定义的助手场景：{agent_id}")
    return AGENTS[agent_id]()


def list_agents():
    """场景清单，给页面下拉框和文档用。"""
    return [{"id": a.id, "name": a.name, "description": a.description,
             "boundary": a.boundary, "allowed_tools": list(a.allowed_tools)}
            for a in (cls() for cls in AGENTS.values())]
