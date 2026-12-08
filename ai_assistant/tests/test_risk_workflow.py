# -*- coding: utf-8 -*-
"""
AI 风险预审 Workflow 的测试。

跑法：python -m pytest ai_assistant/tests -v
"""
import pytest

from ai_assistant.workflows import WorkflowError, load_workflow, run
from ai_assistant.workflows import engine
from ai_assistant.workflows.engine import step

# 信用贷 10 类必交材料（与 rules/material_rules.json 对应）
BASE_MATERIALS = [
    "营业执照", "法人身份证", "公司章程", "近3年财务报表", "纳税申报表",
    "银行流水", "购销合同", "经营场所证明", "征信授权书", "其他补充材料",
]

FORBIDDEN = ("credit_pass", "risk_conclusion", "suggest_amount", "reviewer_signoff")


def make_app(amount=120, term=12, industry="软件和信息技术服务业",
             product_code="CREDIT_LOAN", materials=None, integrity_rate=None):
    """造一份申请：默认 120 万 / 12 个月 / 软件业 / 材料齐全。"""
    if materials is None:
        materials = [{"material_type": t, "check_status": "OK"} for t in BASE_MATERIALS]
    app = {
        "app_no": "SQ20261109-002",
        "product_code": product_code,
        "enterprise_name": "测试科技有限公司",
        "industry": industry,
        "apply_amount": amount,
        "apply_term_months": term,
        "materials": materials,
    }
    if integrity_rate is not None:
        app["integrity_rate"] = integrity_rate
    return app


def run_wf(application):
    return run("risk_review", {"application": application})


def codes(output):
    return [s["code"] for s in output["risk_signals"]]


def find_check(output, code):
    return next(c for c in output["rule_checks"] if c["code"] == code)


# ---------------- 一、配置与入口 ----------------
def test_config_all_steps_registered():
    """8 个步骤的类型都要有实现。"""
    cfg = load_workflow("risk_review")
    assert len(cfg["steps"]) == 8
    for s in cfg["steps"]:
        assert s["type"] in engine.HANDLERS


def test_missing_app_no_raises():
    """没有申请编号，无法定位对象，应直接失败。"""
    app = make_app()
    app.pop("app_no")
    with pytest.raises(WorkflowError):
        run_wf(app)


def test_invalid_amount_raises():
    """金额不是数字，属于脏数据，不应进入规则判定。"""
    app = make_app()
    app["apply_amount"] = "十万"
    with pytest.raises(WorkflowError):
        run_wf(app)


# ---------------- 二、硬规则 ----------------
def test_amount_out_of_bank_range_is_high():
    """超过全行 50~500 万受理范围，应判为高风险并生成阻断待办。"""
    out = run_wf(make_app(amount=600))["output"]
    chk = find_check(out, "AMOUNT_RANGE")
    assert chk["passed"] is False and chk["level"] == "HIGH"
    assert "AMOUNT_RANGE" in codes(out)
    assert any(t["type"] == "BLOCKING" for t in out["human_review_items"])


def test_amount_exceeds_product_limit_is_medium():
    """信用贷单笔上限 200 万：250 万在行内范围内，但超产品上限，记中风险。"""
    out = run_wf(make_app(amount=250))["output"]
    chk = find_check(out, "AMOUNT_PRODUCT_LIMIT")
    assert chk["passed"] is False and chk["level"] == "MEDIUM"
    assert find_check(out, "AMOUNT_RANGE")["passed"] is True


def test_term_exceeds_product_limit():
    """信用贷最长 12 个月：24 个月超产品期限。"""
    out = run_wf(make_app(term=24))["output"]
    chk = find_check(out, "TERM_PRODUCT_LIMIT")
    assert chk["passed"] is False
    assert "TERM_PRODUCT_LIMIT" in codes(out)


def test_boundary_values_pass():
    """边界值 50 万、1 个月属于合法范围，不应产生金额/期限类信号。"""
    out = run_wf(make_app(amount=50, term=1))["output"]
    assert find_check(out, "AMOUNT_RANGE")["passed"] is True
    assert find_check(out, "TERM_RANGE")["passed"] is True
    assert find_check(out, "AMOUNT_PRODUCT_LIMIT")["passed"] is True
    assert "AMOUNT_RANGE" not in codes(out)


# ---------------- 三、行业分类 ----------------
def test_cautious_industry_gives_high_signal():
    """纺织业为审慎类，应给高风险行业信号，并带上关注点。"""
    out = run_wf(make_app(industry="纺织业"))["output"]
    assert out["industry_level"] == "CAUTIOUS"
    assert out["industry_label"] == "审慎类"
    assert "INDUSTRY_CAUTIOUS" in codes(out)
    assert any("出口占比" in f for f in out["industry_focus"])


def test_encourage_industry_has_no_downturn_signal():
    """鼓励类行业不应出现"景气度下行"这种反向样例信号。"""
    out = run_wf(make_app(industry="软件和信息技术服务业"))["output"]
    assert out["industry_level"] == "ENCOURAGE"
    assert "INDUSTRY_DOWNTURN" not in codes(out)


def test_unknown_industry_falls_back_to_neutral():
    """知识库没收录的行业按一般类处理，并生成待人工补充的提示。"""
    out = run_wf(make_app(industry="制造业"))["output"]
    assert out["industry_level"] == "NEUTRAL"
    assert find_check(out, "INDUSTRY_CLASSIFIED")["passed"] is False
    assert any(t["type"] == "VERIFY" and "行业" in t["text"] for t in out["human_review_items"])


# ---------------- 四、产品匹配与专项材料 ----------------
def test_mortgage_product_requires_mortgage_proof():
    """抵押快贷缺抵押物证明：专项材料检查不通过，产品匹配也判不匹配。"""
    out = run_wf(make_app(product_code="MORTGAGE_LOAN", amount=300, term=36))["output"]
    chk = find_check(out, "REQUIRED_MATERIAL")
    assert chk["passed"] is False and "抵押物证明" in chk["text"]

    m = next(x for x in out["policy_match"] if x["product_code"] == "MORTGAGE_LOAN")
    assert m["match"] is False and "抵押物证明" in m["reason"]


def test_policy_match_covers_all_products():
    """三个产品都要给出匹配结论，且当前产品要有标记。"""
    out = run_wf(make_app())["output"]
    assert len(out["policy_match"]) == 3
    current = [x for x in out["policy_match"] if x["is_current"]]
    assert len(current) == 1 and current[0]["product_code"] == "CREDIT_LOAN"


# ---------------- 五、材料缺口与置信度 ----------------
def test_material_gap_signal_by_rate():
    """完整性 55% 低于 60% 临界线，应升级为高风险信号。"""
    out = run_wf(make_app(integrity_rate=55))["output"]
    sig = next(s for s in out["risk_signals"] if s["code"] == "MATERIAL_GAP")
    assert sig["level"] == "HIGH"
    assert out["integrity_source"] == "MATERIAL_WORKFLOW"


def test_integrity_self_calculated_when_not_given():
    """没传完整性结果时，按已报材料现算，并标明来源为自算。"""
    mats = [{"material_type": "营业执照", "check_status": "OK"},
            {"material_type": "银行流水", "check_status": "WARN"},
            {"material_type": "购销合同", "check_status": "MISS"}]
    out = run_wf(make_app(materials=mats))["output"]
    assert out["integrity_rate"] == 50.0
    assert out["integrity_source"] == "SELF_CALC"


def test_no_integrity_result_asks_human():
    """既没传完整性也没材料时，应提示先跑材料检查，而不是瞎猜。"""
    out = run_wf(make_app(materials=[]))["output"]
    assert out["integrity_source"] == "NONE"
    assert any(t["type"] == "VERIFY" and "材料完整性" in t["text"] for t in out["human_review_items"])


def test_confidence_is_deterministic():
    """置信度由规则推导，同一输入两次运行结果必须一致。"""
    a = run_wf(make_app(amount=250))["output"]["confidence"]
    b = run_wf(make_app(amount=250))["output"]["confidence"]
    assert a == b


def test_low_confidence_triggers_human_review():
    """多项硬规则不通过时，置信度应跌破 80% 并给出转人工提示。"""
    out = run_wf(make_app(amount=480, term=36, industry="纺织业", integrity_rate=40))["output"]
    assert out["confidence"] < 0.8
    assert out["confidence_level"] == "low"
    assert any(t["type"] == "LOW_CONFIDENCE" for t in out["human_review_items"])


# ---------------- 六、红线与可追溯 ----------------
def test_output_has_no_forbidden_fields():
    """输出结构里不允许出现任何决策类字段（递归检查）。"""
    out = run_wf(make_app(amount=250, industry="纺织业"))["output"]

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                assert k not in FORBIDDEN, f"出现禁止字段：{k}"
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(out)
    assert "不构成准入" in out["disclaimer"] or "不输出" in out["disclaimer"]


def test_red_line_guard_blocks_forbidden_field():
    """红线校验必须真的能拦住——人为塞一个决策字段，Workflow 应整体失败。"""
    @step("inject_bad_field")
    def inject_bad_field(ctx, step_cfg):
        ctx["output"] = {"risk_conclusion": "低风险"}

    cfg = {
        "id": "guard_test", "name": "红线测试",
        "steps": [
            {"id": "s1", "type": "inject_bad_field"},
            {"id": "s2", "type": "red_line_guard", "config": {"forbidden": list(FORBIDDEN)}},
        ],
    }
    with pytest.raises(WorkflowError):
        run(cfg)


def test_trace_records_every_step():
    """trace 要逐步记录，页面上才能展示每一步耗时。"""
    r = run_wf(make_app())
    assert len(r["trace"]) == 8
    assert all(t["status"] == "OK" for t in r["trace"])
    assert all("ms" in t for t in r["trace"])
