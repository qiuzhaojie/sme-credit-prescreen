# -*- coding: utf-8 -*-
"""
材料完整性检查 Workflow 的各步骤实现。

判定口径与 AI 预审服务保持一致：OK=完整、WARN=待补正、MISS=缺失，
区别在于这里把"规则"从代码里挪到了 rules/material_rules.json。
"""
import json
import os

from .engine import WF_DIR, WorkflowError, step


def _load_json(rel_path):
    path = os.path.join(WF_DIR, rel_path)
    if not os.path.exists(path):
        raise WorkflowError(f"规则文件不存在：{rel_path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@step("normalize_app")
def normalize_app(ctx, step_cfg):
    """把外部传进来的申请数据整理成统一格式，顺便把脏数据挡住。"""
    raw = ctx["inputs"].get("application") or {}
    if not raw.get("app_no"):
        raise WorkflowError("缺少 app_no，无法定位是哪份申请")

    materials = []
    for m in raw.get("materials") or []:
        mtype = (m.get("material_type") or "").strip()
        if not mtype:
            continue
        status = (m.get("check_status") or "MISS").upper()
        if status not in ("OK", "WARN", "MISS"):
            status = "MISS"
        materials.append({
            "material_type": mtype,
            "check_status": status,
            "remark": m.get("remark") or "",
        })

    ctx["state"]["app"] = {
        "app_no": raw["app_no"],
        "product_code": raw.get("product_code") or "CREDIT_LOAN",
        "enterprise_name": raw.get("enterprise_name") or "",
        "industry": raw.get("industry") or "",
        "materials": materials,
    }


@step("load_rules")
def load_rules(ctx, step_cfg):
    """读取材料规则（产品必交清单、阈值），存进 state 给后面几步用。"""
    rel = (step_cfg.get("config") or {}).get("path")
    if not rel:
        raise WorkflowError("load_rules 步骤缺少 config.path")
    ctx["state"]["rules"] = _load_json(rel)


@step("check_materials")
def check_materials(ctx, step_cfg):
    """按产品的必交清单逐类判定：完整 / 待补正 / 缺失。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]

    product = rules["products"].get(app["product_code"])
    if not product:
        raise WorkflowError(f"产品未配置必交材料：{app['product_code']}")

    # 同一类材料可能重复上传，取"最好"的那个状态
    priority = {"OK": 3, "WARN": 2, "MISS": 1}
    by_type = {}
    for m in app["materials"]:
        old = by_type.get(m["material_type"])
        if not old or priority[m["check_status"]] > priority[old["check_status"]]:
            by_type[m["material_type"]] = m

    items, missing, warnings = [], [], []
    for mtype in product["required"]:
        hit = by_type.get(mtype)
        status = hit["check_status"] if hit else "MISS"
        remark = hit["remark"] if hit else "未提交"
        items.append({
            "material_type": mtype,
            "status": status,
            "status_text": rules["status_text"][status],
            "remark": remark,
        })
        if status == "MISS":
            missing.append(mtype)
        elif status == "WARN":
            warnings.append(mtype)

    ctx["state"]["result"] = {
        "items": items,
        "missing": missing,
        "warnings": warnings,
        "required_count": len(product["required"]),
        "ok_count": sum(1 for i in items if i["status"] == "OK"),
    }


@step("score_integrity")
def score_integrity(ctx, step_cfg):
    """完整性得分：OK 记 1 分、待补正记 0.5 分、缺失 0 分。"""
    result = ctx["state"]["result"]
    rules = ctx["state"]["rules"]
    total = result["required_count"]

    points = sum(1 if i["status"] == "OK" else 0.5 if i["status"] == "WARN" else 0
                 for i in result["items"])
    rate = round(points / total * 100, 1) if total else 0.0

    th = rules["thresholds"]
    if rate >= th["complete_rate"]:
        grade = "完整"
    elif rate >= th["supplement_rate"]:
        grade = "待补正"
    else:
        grade = "不完整"

    result["rate"] = rate
    result["grade"] = grade


@step("build_human_todo")
def build_human_todo(ctx, step_cfg):
    """按缺件情况生成"要人来做什么"，AI 只列事项，不做决定。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    result = ctx["state"]["result"]

    allow_later = rules["products"][app["product_code"]].get("allow_later", [])
    blocking = [t for t in result["missing"] if t not in allow_later]
    later = [t for t in result["missing"] if t in allow_later]
    need_more_n = rules["thresholds"]["need_more_missing_count"]

    todos = []
    later_tip = f"，另有 {len(later)} 项允许后补" if later else ""
    if len(blocking) >= need_more_n:
        todos.append({
            "type": "NEED_MORE",
            "text": f"缺件 {len(blocking)} 项（{'、'.join(blocking)}）{later_tip}，建议发起补件，补齐后再提交复核",
        })
    elif blocking:
        todos.append({
            "type": "SUPPLEMENT",
            "text": f"缺少 {'、'.join(blocking)}{later_tip}，请客户经理确认能否在本单内补齐",
        })

    if later:
        todos.append({
            "type": "NOTE",
            "text": f"{'、'.join(later)} 允许后补，不阻断本次受理",
        })

    if result["warnings"]:
        todos.append({
            "type": "VERIFY",
            "text": f"{len(result['warnings'])} 项材料待补正（{'、'.join(result['warnings'])}），需人工核实原件",
        })

    todos.append({
        "type": "HUMAN_REVIEW",
        "text": "材料完整性结论仅供参考，是否受理、是否补件、是否进入复核由人工决定",
    })

    ctx["state"]["todos"] = todos


@step("format_output")
def format_output(ctx, step_cfg):
    """整理成页面可直接渲染的结构化结果。"""
    app = ctx["state"]["app"]
    rules = ctx["state"]["rules"]
    result = ctx["state"]["result"]
    cfg = ctx["workflow"]

    ctx["output"] = {
        "workflow": cfg["id"],
        "workflow_version": cfg.get("version"),
        "policy_version": rules["meta"]["version"],
        "app_no": app["app_no"],
        "product_code": app["product_code"],
        "product_name": rules["products"][app["product_code"]]["name"],
        "integrity_rate": result["rate"],
        "grade": result["grade"],
        "counts": {
            "required": result["required_count"],
            "ok": result["ok_count"],
            "warn": len(result["warnings"]),
            "missing": len(result["missing"]),
        },
        "items": result["items"],
        "missing": result["missing"],
        "warnings": result["warnings"],
        "human_review_items": ctx["state"]["todos"],
    }
