# -*- coding: utf-8 -*-
"""
材料完整性 Workflow 命令行运行演示。

作用：不启动网页，直接在终端里展示材料 Workflow 的
  ① 节点定义（material_check.json 里的 7 个步骤）；
  ② 真实执行轨迹（engine 记录的每一步耗时）；
  ③ 结构化输出（完整性得分、缺件清单、待人工确认事项）。

用法（在项目根目录）：
    python ai_assistant/show_workflow_demo.py

数据来源：业务库中的真实申请（默认 SQ20261020-003），
和页面上看到的是同一份数据，跑出来的结果也一致。
"""
import json
import os
import sys

# 保证能在项目根目录下直接运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402  Flask 应用上下文（读业务库要用）
from ai_assistant.workflows import load_workflow, run  # noqa: E402

APP_NO = "SQ20261020-003"  # 演示用的申请编号


def line(ch="=", n=66):
    print(ch * n)


def build_payload(app_no):
    """从业务数据库读申请，拼成 Workflow 需要的输入（与工具 get_risk_review 相同口径）。"""
    from models import CreditApplication

    a = CreditApplication.query.filter_by(app_no=app_no).first()
    if a is None:
        print(f"未找到申请编号 {app_no}，请先运行 python seed_data.py 生成演示数据。")
        sys.exit(1)
    ent = a.enterprise
    return a, {
        "app_no": a.app_no,
        "product_code": a.product_code,
        "enterprise_name": ent.ent_name if ent else "",
        "industry": ent.industry if ent else "",
        "apply_amount": a.apply_amount,
        "apply_term_months": a.apply_term_months,
        "purpose": a.purpose or "",
        "materials": [{"material_type": m.material_type, "check_status": m.check_status,
                       "remark": m.remark or ""} for m in a.materials],
    }


def main():
    # 读业务库必须在 Flask 应用上下文里（网页请求天然满足，命令行要手动开）
    with app.app_context():
        _run_demo()


def _run_demo():
    line()
    print(" 材料完整性 Workflow 运行演示 —— 节点定义 + 执行轨迹 + 结构化输出")
    line()

    # ① 节点定义：直接读配置文件，配置里写什么，执行器就跑什么
    cfg = load_workflow("material_check")
    print(f"[1] Workflow 配置：ai_assistant/workflows/material_check.json（v{cfg.get('version')}）")
    print("    7 个步骤由同一个通用执行器按顺序执行，某步失败走异常分支并整体报错：\n")
    for s in cfg["steps"]:
        print(f"    {s['id']:<4}{s.get('name', s['type']):<24}{s['type']}")
    print()

    # ② 真实执行：从业务库取数 → 跑 Workflow → 拿 trace 与 output
    a, payload = build_payload(APP_NO)
    product = payload["product_code"]
    print(f"[2] 执行输入：{a.app_no} · {payload['enterprise_name']} · {product}")
    print("    （数据来自业务库，与页面演示同一份）\n")

    result = run("material_check", {"application": payload})
    out = result["output"]

    print("[3] 执行轨迹（engine 逐步真实计时）：")
    total = 0.0
    for t in result["trace"]:
        total += t["ms"]
        print(f"    {t['step']:<4}{t['name']:<26}{t['status']:<6}{t['ms']:.2f} ms")
    ok_cnt = sum(1 for t in result["trace"] if t["status"] == "OK")
    print(f"    合计 {ok_cnt}/{len(result['trace'])} 步成功，总耗时 {total:.2f} ms\n")

    # ③ 结构化输出：只挑关键字段展示，完整 JSON 可在接口 /api/agent 里看到
    c = out["counts"]
    print("[4] 结构化输出：")
    print(f"    完整性 {out['integrity_rate']}%（判定：{out['grade']}）    政策版本 {out['policy_version']}")
    print(f"    必交 {c['required']} 类：完整 {c['ok']} / 待补正 {c['warn']} / 缺失 {c['missing']}")
    print(f"    缺失：{'、'.join(out['missing'])}")
    if out["warnings"]:
        print(f"    待补正：{'、'.join(out['warnings'])}")
    print(f"    待人工确认事项 {len(out['human_review_items'])} 条：")
    for item in out["human_review_items"]:
        print(f"      · [{item['type']}] {item['text']}")

    print()
    print("红线说明：Workflow 全程不输出授信结论、建议额度等决策字段（s7 步骤负责拦截）。",
          end="\n\n")
    line()


if __name__ == "__main__":
    main()
