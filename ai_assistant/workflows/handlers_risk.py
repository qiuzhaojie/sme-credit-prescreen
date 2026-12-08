# -*- coding: utf-8 -*-
"""
AI 风险预审 Workflow 的各步骤实现。

分层原则（规则能确定的用规则，开放性总结再用模型）：
  - 金额、期限、行业分类、产品匹配、材料缺口 —— 全部走确定性规则，结果可复现；
  - 风险信号的文字描述、汇总说明 —— 由 Mock 模型按模板整理（换真模型只改这一段）；
  - 无论哪层，都不输出准入结论、风险结论、建议额度、复核签署这四个字段。
"""
import json
import os

from .engine import WF_DIR, WorkflowError, step


def _load_rule(rel_path):
    path = os.path.join(WF_DIR, rel_path)
    if not os.path.exists(path):
        raise WorkflowError(f"规则文件不存在：{rel_path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@step("normalize_risk_input")
def normalize_risk_input(ctx, step_cfg):
    """整理申请与企业数据，把缺失、非数字这类脏数据挡在 Workflow 入口。"""
    raw = ctx["inputs"].get("application") or {}
    if not raw.get("app_no"):
        raise WorkflowError("缺少 app_no，无法定位是哪份申请")

    try:
        amount = float(raw.get("apply_amount"))
    except (TypeError, ValueError):
        raise WorkflowError("申请金额缺失或不是有效数字")
    try:
        term = int(raw.get("apply_term_months"))
    except (TypeError, ValueError):
        raise WorkflowError("申请期限缺失或不是有效数字")

    materials = []
    for m in raw.get("materials") or []:
        mtype = (m.get("material_type") or "").strip()
        if not mtype:
            continue
        status = (m.get("check_status") or "MISS").upper()
        if status not in ("OK", "WARN", "MISS"):
            status = "MISS"
        materials.append({"material_type": mtype, "check_status": status})

    # 材料完整性优先用材料 Workflow 的输出；没传就按已报材料自算，并标明来源
    rate = raw.get("integrity_rate")
    if rate is None and materials:
        points = sum(1 if m["check_status"] == "OK" else 0.5 if m["check_status"] == "WARN" else 0
                     for m in materials)
        rate = round(points / len(materials) * 100, 1)
        rate_source = "SELF_CALC"
    elif rate is not None:
        rate = round(float(rate), 1)
        rate_source = "MATERIAL_WORKFLOW"
    else:
        rate_source = "NONE"

    ctx["state"]["app"] = {
        "app_no": raw["app_no"],
        "enterprise_name": raw.get("enterprise_name") or "",
        "industry": (raw.get("industry") or "").strip(),
        "product_code": raw.get("product_code") or "CREDIT_LOAN",
        "apply_amount": amount,
        "apply_term_months": term,
        "purpose": raw.get("purpose") or "",
        "materials": materials,
        "integrity_rate": rate,
        "rate_source": rate_source,
    }


@step("load_risk_rules")
def load_risk_rules(ctx, step_cfg):
    """读取风险规则（限额、行业分类、产品上限、信号库、置信度权重）。"""
    rel = (step_cfg.get("config") or {}).get("path")
    if not rel:
        raise WorkflowError("load_risk_rules 步骤缺少 config.path")
    ctx["state"]["rules"] = _load_rule(rel)


@step("rule_checks")
def rule_checks(ctx, step_cfg):
    """硬规则判定：能机械判断的一律在此完成，不交给模型。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    limits = rules["limits"]
    checks = []

    def add(code, name, passed, level, text):
        checks.append({"code": code, "name": name, "passed": passed,
                       "level": level if not passed else "LOW", "text": text})

    amount, term = app["apply_amount"], app["apply_term_months"]

    # 1. 全行受理范围
    ok = limits["amount_min"] <= amount <= limits["amount_max"]
    add("AMOUNT_RANGE", "申请金额是否在受理范围", ok, "HIGH",
        f"申请金额 {amount:g} 万元在 {limits['amount_min']}~{limits['amount_max']} 万元范围内" if ok
        else f"申请金额 {amount:g} 万元超出 {limits['amount_min']}~{limits['amount_max']} 万元受理范围，不予受理")

    ok = limits["term_min"] <= term <= limits["term_max"]
    add("TERM_RANGE", "申请期限是否在受理范围", ok, "HIGH",
        f"申请期限 {term} 个月在 {limits['term_min']}~{limits['term_max']} 个月范围内" if ok
        else f"申请期限 {term} 个月超出 {limits['term_min']}~{limits['term_max']} 个月受理范围，不予受理")

    # 2. 与具体产品的额度/期限上限比对
    product = rules["products"].get(app["product_code"])
    if not product:
        raise WorkflowError(f"产品未配置风险规则：{app['product_code']}")

    ok = amount <= product["amount_max"]
    add("AMOUNT_PRODUCT_LIMIT", "申请金额是否在产品额度内", ok, "MEDIUM",
        f"申请金额未超过{product['name']}单笔上限 {product['amount_max']} 万元" if ok
        else f"申请金额 {amount:g} 万元超过{product['name']}单笔上限 {product['amount_max']} 万元，需调整产品方案")

    ok = term <= product["term_max"]
    add("TERM_PRODUCT_LIMIT", "申请期限是否在产品期限内", ok, "MEDIUM",
        f"申请期限未超过{product['name']}最长 {product['term_max']} 个月" if ok
        else f"申请期限 {term} 个月超过{product['name']}最长 {product['term_max']} 个月，需调整期限")

    # 3. 行业是否在知识库分类中
    ind = rules["industries"].get(app["industry"])
    known = ind is not None
    add("INDUSTRY_CLASSIFIED", "所属行业是否有明确分类", known, "LOW",
        f"所属行业「{app['industry']}」为{ind['label']}（知识库已收录）" if known
        else f"所属行业「{app['industry']}」未收录于知识库分类，需人工补充行业判断")

    # 4. 产品要求的专项材料是否具备
    lacking = []
    for mtype in product.get("require_materials", []):
        hit = next((m for m in app["materials"] if m["material_type"] == mtype), None)
        if not hit or hit["check_status"] == "MISS":
            lacking.append(mtype)
    ok = not lacking
    add("REQUIRED_MATERIAL", "产品专项材料是否齐备", ok, "MEDIUM",
        "产品要求的专项材料均已提交" if ok
        else f"{product['name']}要求的专项材料未提交：{'、'.join(lacking)}")

    ctx["state"]["checks"] = checks
    ctx["state"]["industry_info"] = ind or rules["industry_default"]
    ctx["state"]["industry_known"] = known
    ctx["state"]["product"] = product


@step("policy_match")
def policy_match(ctx, step_cfg):
    """按额度、期限、专项材料三条，逐个产品给出是否匹配与理由（对应 AI-Cap-02）。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    known_types = {m["material_type"] for m in app["materials"] if m["check_status"] != "MISS"}

    matches = []
    for code, p in rules["products"].items():
        reasons, ok = [], True
        if app["apply_amount"] > p["amount_max"]:
            ok = False
            reasons.append(f"金额超出单笔上限 {p['amount_max']} 万元")
        if app["apply_term_months"] > p["term_max"]:
            ok = False
            reasons.append(f"期限超出最长 {p['term_max']} 个月")
        lacking = [m for m in p.get("require_materials", []) if m not in known_types]
        if lacking:
            ok = False
            reasons.append(f"缺少专项材料 {'、'.join(lacking)}")

        matches.append({
            "product": p["name"],
            "product_code": code,
            "is_current": code == app["product_code"],
            "match": ok,
            "reason": "；".join(reasons) if reasons else "金额、期限与专项材料均满足该产品要求",
        })

    ctx["state"]["matches"] = matches


@step("collect_signals")
def collect_signals(ctx, step_cfg):
    """汇总风险信号：规则判出的在前，Mock 样例信号在后，逐条标注来源。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    ind = ctx["state"]["industry_info"]

    signals = []

    # ---- 规则类信号（确定性）----
    for c in ctx["state"]["checks"]:
        if not c["passed"]:
            signals.append({
                "code": c["code"],
                "level": c["level"],
                "text": c["text"],
                "source": "RULE",
            })

    ind_text = {
        "ENCOURAGE": ("INDUSTRY_ENCOURAGE", "LOW", f"所属行业为鼓励类，审核重点：{'、'.join(ind['focus'])}"),
        "SUPPORT": ("INDUSTRY_FOCUS", "MEDIUM", f"所属行业为适度支持类，需关注：{'、'.join(ind['focus'])}"),
        "CAUTIOUS": ("INDUSTRY_CAUTIOUS", "HIGH", f"所属行业为审慎类，需重点核查：{'、'.join(ind['focus'])}"),
        "NEUTRAL": ("INDUSTRY_UNKNOWN", "MEDIUM", "行业未分类，按一般类处理，需人工补充行业风险判断"),
    }[ind["level"]]
    signals.append({"code": ind_text[0], "level": ind_text[1], "text": ind_text[2], "source": "RULE"})

    # ---- 材料缺口信号 ----
    rate = app["integrity_rate"]
    gap = rules["material_gap"]
    if rate is not None and rate < gap["rate_warning"]:
        level = "HIGH" if rate < gap["rate_critical"] else "MEDIUM"
        src_tip = "（按已报材料自算）" if app["rate_source"] == "SELF_CALC" else ""
        signals.append({
            "code": "MATERIAL_GAP",
            "level": level,
            "text": f"材料完整性 {rate}%{src_tip}，低于 {gap['rate_warning']}% 建议线，缺件会影响风险判断",
            "source": "RULE",
        })

    # ---- Mock 样例信号（无真实数据源，仅演示结构）----
    mock = rules["mock_signals"]
    signals.append(dict(mock["litigation"], source="MOCK"))
    signals.append(dict(mock["tax_fluctuation"], source="MOCK"))
    if ind["level"] != "ENCOURAGE":  # 鼓励类行业不给"景气度下行"这种反向信号
        sig = dict(mock["industry_downturn"], source="MOCK")
        if ind["level"] == "CAUTIOUS":
            sig["level"] = "HIGH"
            sig["text"] = sig["text"].replace("建议关注订单与回款", "外贸订单波动风险较高，建议核查在手订单与出口占比")
        signals.append(sig)

    # 去重（同 code 只留第一条）
    seen, uniq = set(), []
    for s in signals:
        if s["code"] in seen:
            continue
        seen.add(s["code"])
        uniq.append(s)

    ctx["state"]["signals"] = uniq
    ctx["state"]["summary"] = {
        lvl: sum(1 for s in uniq if s["level"] == lvl) for lvl in ("HIGH", "MEDIUM", "LOW")
    }


@step("score_confidence")
def score_confidence(ctx, step_cfg):
    """
    置信度由确定性因素推导（不使用随机数），同类输入结果可复现：
      基础分 - 规则未通过项扣分 - 未收录行业扣分 - 风险信号扣分（Mock 信号只算一半权重）
    低于 human_threshold 时标记"建议转人工预审"。
    """
    rules = ctx["state"]["rules"]
    cfg = rules["confidence"]
    app, checks, signals = ctx["state"]["app"], ctx["state"]["checks"], ctx["state"]["signals"]

    score = cfg["base"]
    failed = [c for c in checks if not c["passed"]]
    score -= len(failed) * cfg["penalty_rule_fail"]
    if not ctx["state"]["industry_known"]:
        score -= cfg["penalty_unknown_industry"]

    for s in signals:
        weight = 1.0 if s["source"] == "RULE" else 0.5
        if s["level"] == "HIGH":
            score -= cfg["penalty_high"] * weight
        elif s["level"] == "MEDIUM":
            score -= cfg["penalty_medium"] * weight

    score = max(cfg["floor"], round(score, 2))
    ctx["state"]["confidence"] = score
    ctx["state"]["low_confidence"] = score < cfg["human_threshold"]


@step("format_risk_output")
def format_risk_output(ctx, step_cfg):
    """整理成页面可直接渲染的结构化结果；这里的"suggestion"只是文字整理，不是结论。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    ind = ctx["state"]["industry_info"]
    product = ctx["state"]["product"]
    summary = ctx["state"]["summary"]
    signals = ctx["state"]["signals"]
    checks = ctx["state"]["checks"]
    cfg = ctx["workflow"]
    confidence = ctx["state"]["confidence"]
    th = rules["confidence"]["human_threshold"]

    # ---- 待人工确认事项 ----
    todos = []
    for c in checks:
        if not c["passed"] and c["level"] == "HIGH":
            todos.append({"type": "BLOCKING", "text": f"{c['text']}，须由人工确认处理方式"})
    if ctx["state"]["low_confidence"]:
        todos.append({"type": "LOW_CONFIDENCE",
                      "text": f"置信度 {int(confidence * 100)}%，低于 {int(th * 100)}%，建议转人工预审，不得作为复核依据"})
    if app["rate_source"] == "NONE":
        todos.append({"type": "VERIFY", "text": "未取得材料完整性结果，建议先执行材料检查 Workflow 再复核"})
    if not ctx["state"]["industry_known"]:
        todos.append({"type": "VERIFY", "text": "行业未收录于知识库分类，需人工补充行业判断依据"})
    todos.append({"type": "HUMAN_REVIEW",
                  "text": "以上均为 AI 辅助分析，不构成准入或风险结论，最终结论须由人工复核签署确定"})

    # ---- 汇总文字（Mock 模型按模板整理，不含结论）----
    rule_n = sum(1 for s in signals if s["source"] == "RULE")
    mock_n = len(signals) - rule_n
    suggestion = (
        f"本次申请金额 {app['apply_amount']:g} 万元、期限 {app['apply_term_months']} 个月，"
        f"所属行业为{ind['label']}；硬规则 {len(checks)} 项中 {len(checks) - len([c for c in checks if not c['passed']])} 项通过。"
        f"共汇总风险信号 {len(signals)} 条（高 {summary['HIGH']} / 中 {summary['MEDIUM']} / 低 {summary['LOW']}），"
        f"其中规则判定 {rule_n} 条、样例信号 {mock_n} 条。"
        "AI 仅提供风险提示与依据，是否准入、授信方案如何确定，须由人工复核决定。"
    )

    ctx["output"] = {
        "workflow": cfg["id"],
        "workflow_version": cfg.get("version"),
        "policy_version": rules["meta"]["version"],
        "app_no": app["app_no"],
        "enterprise_name": app["enterprise_name"],
        "industry": app["industry"] or "未填写",
        "industry_level": ind["level"],
        "industry_label": ind["label"],
        "industry_focus": ind["focus"],
        "product_code": app["product_code"],
        "product_name": product["name"],
        "apply_amount": app["apply_amount"],
        "apply_term_months": app["apply_term_months"],
        "integrity_rate": app["integrity_rate"],
        "integrity_source": app["rate_source"],
        "rule_checks": checks,
        "policy_match": ctx["state"]["matches"],
        "risk_signals": signals,
        "signal_summary": summary,
        "confidence": confidence,
        "confidence_level": "low" if ctx["state"]["low_confidence"] else "normal",
        "suggestion": suggestion,
        "human_review_items": todos,
        "data_source_note": "风险信号中标注 MOCK 的为演示用样例数据，未接入真实工商/司法/税务数据源；标注 RULE 的由确定性规则计算得出。",
        "disclaimer": "AI 只提供建议、依据与置信度，不输出准入结论、综合风险结论、建议授信额度与复核签署意见。",
    }
