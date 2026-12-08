# -*- coding: utf-8 -*-
"""
材料完整性检查 Workflow 的测试。

跑法：python -m pytest ai_assistant/tests -v
"""
import pytest

from ai_assistant.workflows import ConfigError, WorkflowError, load_workflow, run
from ai_assistant.workflows import engine

# 信用贷标准必交的 10 类（与 rules/material_rules.json 对应）
BASE_MATERIALS = [
    "营业执照", "法人身份证", "公司章程", "近3年财务报表", "纳税申报表",
    "银行流水", "购销合同", "经营场所证明", "征信授权书", "其他补充材料",
]


def make_application(missing=(), warn=(), product_code="CREDIT_LOAN", materials=None):
    """造一份申请：默认 10 类材料全部 OK，按参数把它们改成缺失/待补正。"""
    if materials is None:
        materials = []
        for t in BASE_MATERIALS:
            if t in missing:
                status, remark = "MISS", "客户尚未提交"
            elif t in warn:
                status, remark = "WARN", "版本较旧，需确认"
            else:
                status, remark = "OK", ""
            materials.append({"material_type": t, "check_status": status, "remark": remark})
    return {
        "app_no": "SQ20261109-001",
        "product_code": product_code,
        "enterprise_name": "测试科技有限公司",
        "industry": "软件和信息技术服务业",
        "materials": materials,
    }


def run_wf(application):
    return run("material_check", {"application": application})


# ---------------- 一、配置本身 ----------------
def test_config_all_steps_registered():
    """7 个步骤的类型都要有对应实现，否则配置就是废的。"""
    cfg = load_workflow("material_check")
    assert len(cfg["steps"]) == 7
    for s in cfg["steps"]:
        assert s["type"] in engine.HANDLERS


def test_unknown_step_type_raises():
    """配置里写了没实现的步骤类型，应该在加载时就报错。"""
    bad = {"id": "bad", "name": "坏配置", "steps": [{"id": "s1", "type": "no_such_step"}]}
    with pytest.raises(ConfigError):
        load_workflow("material_check")  # 先确保正常配置可加载
        engine.validate(bad)


def test_missing_app_no_raises():
    """没有申请编号就不知道该检查谁，必须报错而不是瞎跑。"""
    with pytest.raises(WorkflowError):
        run_wf({"materials": []})


# ---------------- 二、正常与异常判定 ----------------
def test_all_materials_pass():
    """10 类齐全：100 分、完整、无缺件。"""
    out = run_wf(make_application())["output"]
    assert out["integrity_rate"] == 100
    assert out["grade"] == "完整"
    assert out["missing"] == []
    assert out["counts"]["required"] == 10
    types = [t["type"] for t in out["human_review_items"]]
    assert "NEED_MORE" not in types
    assert "HUMAN_REVIEW" in types


def test_two_missing_triggers_need_more():
    """缺 2 项正好触发"建议补件"阈值。"""
    out = run_wf(make_application(missing={"营业执照", "银行流水"}))["output"]
    assert out["integrity_rate"] == 80
    assert out["grade"] == "待补正"
    assert out["human_review_items"][0]["type"] == "NEED_MORE"
    assert "营业执照" in out["missing"]


def test_three_missing_incomplete():
    """缺 3 项掉到 70 分，判为不完整。"""
    out = run_wf(make_application(missing={"营业执照", "银行流水", "购销合同"}))["output"]
    assert out["integrity_rate"] == 70
    assert out["grade"] == "不完整"


def test_warn_counts_half():
    """待补正按半分计：9 项 OK + 1 项 WARN = 95 分。"""
    out = run_wf(make_application(warn={"近3年财务报表"}))["output"]
    assert out["integrity_rate"] == 95
    assert out["warnings"] == ["近3年财务报表"]
    assert any(t["type"] == "VERIFY" for t in out["human_review_items"])


def test_allow_later_material_not_blocking():
    """其他补充材料允许后补：扣分但不触发补件。"""
    out = run_wf(make_application(missing={"其他补充材料"}))["output"]
    assert out["integrity_rate"] == 90
    types = [t["type"] for t in out["human_review_items"]]
    assert "NOTE" in types
    assert "NEED_MORE" not in types


def test_empty_materials_all_missing():
    """一条材料都没有：0 分、不完整、缺 10 项。"""
    out = run_wf(make_application(materials=[]))["output"]
    assert out["integrity_rate"] == 0
    assert out["grade"] == "不完整"
    assert out["counts"]["missing"] == 10


# ---------------- 三、产品差异 ----------------
def test_mortgage_product_requires_collateral():
    """抵押快贷必须交抵押物证明；同一份材料放到信用贷就不算缺。"""
    mortgage = run_wf(make_application(product_code="MORTGAGE_LOAN"))["output"]
    assert "抵押物证明" in mortgage["missing"]
    assert mortgage["counts"]["required"] == 11

    credit = run_wf(make_application(product_code="CREDIT_LOAN"))["output"]
    assert "抵押物证明" not in credit["missing"]


# ---------------- 四、数据清洗与红线 ----------------
def test_duplicate_material_takes_best_status():
    """同一类材料传了两次（WARN + OK），应按 OK 算，不能误判。"""
    materials = [
        {"material_type": "营业执照", "check_status": "WARN", "remark": "旧版"},
        {"material_type": "营业执照", "check_status": "OK", "remark": ""},
    ]
    out = run_wf(make_application(materials=materials))["output"]
    biz = [i for i in out["items"] if i["material_type"] == "营业执照"][0]
    assert biz["status"] == "OK"


def test_illegal_status_treated_as_missing():
    """状态字段乱填（如 DONE）按缺失处理，避免脏数据被当成通过。"""
    materials = [{"material_type": t, "check_status": "DONE"} for t in BASE_MATERIALS]
    out = run_wf(make_application(materials=materials))["output"]
    assert out["integrity_rate"] == 0


def test_output_has_no_decision_fields():
    """红线：输出里不允许出现准入/风险结论/额度/签署这四类字段。"""
    out = run_wf(make_application(missing={"营业执照"}))["output"]

    def keys(node):
        if isinstance(node, dict):
            for k, v in node.items():
                yield k
                yield from keys(v)
        elif isinstance(node, list):
            for v in node:
                yield from keys(v)

    found = set(keys(out))
    assert not found & {"credit_pass", "risk_conclusion", "suggest_amount", "reviewer_signoff"}


# ---------------- 五、执行轨迹与稳定性 ----------------
def test_trace_records_every_step():
    """trace 里 7 步齐全且都是 OK，耗时字段可用于页面展示。"""
    result = run_wf(make_application())
    assert len(result["trace"]) == 7
    assert all(t["status"] == "OK" for t in result["trace"])
    assert all(t["ms"] >= 0 for t in result["trace"])


def test_same_input_same_output():
    """同样的输入跑两次结果一致（Workflow 里没有随机数）。"""
    a = run_wf(make_application(warn={"银行流水"}))["output"]
    b = run_wf(make_application(warn={"银行流水"}))["output"]
    assert a == b
