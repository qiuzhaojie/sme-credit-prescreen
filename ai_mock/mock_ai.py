# -*- coding: utf-8 -*-
"""
AI Mock 服务：模拟材料归类、政策匹配、风险画像三类 AI 能力。

支持三种模式（用于"AI 失败/字段缺失降级"演示）：
  normal  —— 正常返回完整报告
  missing —— 故意少返回两个字段（policy_json 和 confidence），模拟"AI 返回不完整"
  fail    —— 抛出异常，模拟"AI 服务挂了"
"""
import random
import json


class AIServiceError(Exception):
    """模拟 AI 服务不可用时抛出的异常。"""
    pass


# 12 类标准材料
MATERIAL_TYPES = [
    "营业执照", "法人身份证", "公司章程", "近3年财务报表", "纳税申报表",
    "银行流水", "购销合同", "经营场所证明", "征信授权书", "审计报告",
    "抵押物证明", "其他补充材料",
]


def analyze_application(app_no, materials, mode="normal"):
    """
    模拟 AI 预审：接收申请编号和材料列表，返回结构化报告字典。

    参数：
        app_no    申请编号
        materials 材料对象列表（要有 material_type / check_status 属性）
        mode      normal / missing / fail 三种模式
    返回：
        报告字典（integrity / risk / policy / suggestion / confidence）
    """
    # ---- 模式1：AI 服务直接挂掉 ----
    if mode == "fail":
        raise AIServiceError("AI 服务连接超时（Mock 模拟：模型接口 504）")

    # ---- AI-Cap-01：材料完整性检查 ----
    # 把材料逐个标注结论：OK 通过 / WARN 有疑问 / MISS 缺失
    integrity = []
    for m in materials:
        status = m.check_status or "MISS"
        integrity.append({
            "material_type": m.material_type,
            "status": status,  # OK / WARN / MISS
            "note": m.remark or "",
        })

    # 算一个完整性得分：OK=1 分，WARN=0.5 分，MISS=0 分
    total = len(MATERIAL_TYPES)
    score = sum(1 if i["status"] == "OK" else 0.5 if i["status"] == "WARN" else 0 for i in integrity) / total

    # ---- AI-Cap-03：风险信号汇总 ----
    # MVP 阶段用固定样例信号（接入真实工商/司法数据源后替换）
    risk_signals = [
        {"code": "INDUSTRY_DOWNTURN", "level": "MEDIUM",
         "text": "所属行业近两季度景气度下行（Mock 样例信号）"},
        {"code": "LITIGATION_HISTORY", "level": "LOW",
         "text": "法人一年内无新增涉诉记录"},
        {"code": "TAX_FLUCTUATION", "level": "MEDIUM",
         "text": "近 6 个月纳税额波动超过 30%（Mock 样例信号）"},
    ]

    # ---- AI-Cap-02：政策匹配 ----
    policy = [
        {"product": "小微信用贷", "match": True,
         "reason": "成立满 2 年、纳税正常，符合准入（Mock 规则命中）"},
        {"product": "税易贷", "match": True,
         "reason": "年纳税额满足最低门槛（Mock 规则命中）"},
        {"product": "抵押快贷", "match": False,
         "reason": "未提供抵押物证明（Mock 规则未命中）"},
    ]

    # ---- 预审建议（注意：AI 只给建议，最终结论由人工复核给出）----
    suggestion = (
        "材料完整性 {}%，存在 {} 项缺失、{} 项存疑；"
        "风险信号以中低风险为主，未见高危信号（Mock）。"
        "建议进入人工复核，由客户经理核实缺失材料。"
    ).format(
        round(score * 100),
        sum(1 for i in integrity if i["status"] == "MISS"),
        sum(1 for i in integrity if i["status"] == "WARN"),
    )

    confidence = round(random.uniform(0.82, 0.95), 2)

    # ---- 模式2：故意缺字段（模拟 AI 返回不完整）----
    if mode == "missing":
        return {
            "integrity": integrity,
            "risk": risk_signals,
            # 注意：故意没有 policy 和 confidence 两个字段
            "suggestion": suggestion,
        }

    # ---- 正常模式：返回完整报告 ----
    return {
        "integrity": integrity,
        "risk": risk_signals,
        "policy": policy,
        "suggestion": suggestion,
        "confidence": confidence,
    }


def safe_report_dict(data):
    """把报告字典安全转成 JSON 字符串（存库用）。"""
    return json.dumps(data, ensure_ascii=False)
