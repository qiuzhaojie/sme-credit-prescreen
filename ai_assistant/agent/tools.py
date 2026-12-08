# -*- coding: utf-8 -*-
"""
Agent 工具集：工具先注册，Agent 才能调用。

每个工具就是一个普通 Python 函数 + 一段描述，注册在 TOOL_REGISTRY 里：
  - 描述是给模型看的（让它知道什么时候该调），也方便页面上展示"助手能查什么"；
  - permission 标记读权限，Agent 只能调用自己 allowed_tools 里声明的工具；
  - 返回值统一 {"ok": bool, "data": ..., "error": ...}，失败不抛异常，
    由 Agent 决定是降级回答还是提示重试。

工具读的是业务数据库与 Workflow 输出，不是另建一套数据。
"""
import re

from .. import kb_retriever
from masking import mask_sensitive

# 工具注册表：name -> {name, description, params, permission, func}
TOOL_REGISTRY = {}

# 申请编号格式：SQ20261020-003
APP_NO_PATTERN = re.compile(r"SQ\d{8}-\d{3}", re.I)


class ToolError(Exception):
    """工具执行出错（找不到对象、缺少参数等）。"""


class ToolPermissionError(ToolError):
    """Agent 试图调用未授权的工具。"""


def tool(name, description, params=None, permission="read"):
    """注册一个工具。"""
    def decorator(fn):
        TOOL_REGISTRY[name] = {
            "name": name,
            "description": description,
            "params": params or {},
            "permission": permission,
            "func": fn,
        }
        return fn
    return decorator


def list_tools(names=None):
    """列出工具说明（给模型看的能力清单，也可给页面展示）。"""
    picked = TOOL_REGISTRY.values() if names is None else (
        TOOL_REGISTRY[n] for n in names if n in TOOL_REGISTRY)
    return [{"name": t["name"], "description": t["description"],
             "params": t["params"], "permission": t["permission"]} for t in picked]


def call_tool(name, args=None, allowed=None):
    """
    调用工具。allowed 不为 None 时做权限校验——这是"越权拦截"的第一层，
    第二层在 Agent 运行时（它根本不会去规划没授权的工具）。
    """
    if name not in TOOL_REGISTRY:
        raise ToolError(f"工具不存在：{name}")
    if allowed is not None and name not in allowed:
        raise ToolPermissionError(f"当前助手无权调用工具：{name}")
    return TOOL_REGISTRY[name]["func"](**(args or {}))


# ---------------- 内部：从业务数据库取数 ----------------
def _db_ready():
    """工具读业务库必须在 Flask 应用上下文里（页面请求内天然满足）。"""
    try:
        from flask import has_app_context
    except ImportError:  # 理论上不会发生，Flask 是项目依赖
        return False, "未安装 Flask，无法读取业务数据"
    if not has_app_context():
        return False, "当前不在 Flask 应用上下文中，无法读取业务数据"
    return True, ""


def _load_application(app_no):
    """按申请编号取申请 + 企业，返回 (对象, 错误信息)。"""
    from models import CreditApplication

    ok, err = _db_ready()
    if not ok:
        return None, err
    if not app_no:
        return None, "缺少申请编号"

    app_obj = CreditApplication.query.filter_by(app_no=app_no).first()
    if not app_obj:
        return None, f"未找到申请编号 {app_no}，请确认编号是否正确"
    return app_obj, ""


# ---------------- 工具一：查申请基本信息 ----------------
@tool("get_application", "按申请编号查询授信申请的基本信息、当前状态与所属企业",
      {"app_no": "申请编号，如 SQ20261020-003"})
def get_application(app_no):
    app_obj, err = _load_application(app_no)
    if err:
        return {"ok": False, "data": None, "error": err}

    from models import STATUS_TEXT
    ent = app_obj.enterprise
    data = {
        "app_no": app_obj.app_no,
        "enterprise_name": ent.ent_name if ent else "",
        "industry": ent.industry if ent else "",
        "legal_rep_name": ent.legal_rep_name if ent else "",   # 敏感字段，出口前会被统一打码
        "credit_code": ent.credit_code if ent else "",         # 敏感字段，出口前会被统一打码
        "product_code": app_obj.product_code,
        "apply_amount": app_obj.apply_amount,
        "apply_term_months": app_obj.apply_term_months,
        "purpose": app_obj.purpose or "",
        "status": app_obj.status,
        "status_text": STATUS_TEXT.get(app_obj.status, app_obj.status),
        "created_at": app_obj.created_at.strftime("%Y-%m-%d %H:%M") if app_obj.created_at else "",
    }
    # AI 输入一律脱敏：证件号/联系人等字段在工具出口就被拦掉，
    # 不管以后谁往返回值里加了敏感字段，到达 AI 之前都已经是打码值。
    return {"ok": True, "error": "", "data": mask_sensitive(data)}


# ---------------- 工具二：查材料清单 ----------------
def _required_materials(product_code):
    """读产品必交清单（与材料 Workflow 共用同一份规则文件，避免两套口径）。"""
    import json
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "workflows", "rules", "material_rules.json")
    try:
        with open(path, encoding="utf-8") as f:
            rules = json.load(f)
    except (OSError, ValueError):
        return []
    product = rules.get("products", {}).get(product_code)
    return list(product["required"]) if product else []


@tool("get_materials", "查询某份申请的材料清单与每类材料的核验结论（OK/WARN/MISS）",
      {"app_no": "申请编号"})
def get_materials(app_no):
    app_obj, err = _load_application(app_no)
    if err:
        return {"ok": False, "data": None, "error": err}

    items = [{"material_type": m.material_type,
              "check_status": m.check_status,
              "remark": m.remark or ""} for m in app_obj.materials]

    # 缺件要跟"产品必交清单"比，而不是跟"已上传的记录"比：
    # 客户压根没上传的材料在库里没有记录，只看记录会误判成"不缺"。
    required = _required_materials(app_obj.product_code)
    submitted = {i["material_type"] for i in items if i["check_status"] in ("OK", "WARN")}
    missing = [t for t in required if t not in submitted]

    return {"ok": True, "error": "", "data": {
        "app_no": app_obj.app_no,
        "required_count": len(required),
        "count": len(items),
        "items": items,
        "missing": missing,
        "warnings": [i["material_type"] for i in items if i["check_status"] == "WARN"],
    }}



# ---------------- 工具三：取风险预审结果（内部串起两个 Workflow）----------------
@tool("get_risk_review",
      "对某份申请执行材料检查与风险预审 Workflow，返回完整性、风险信号、置信度与待人工确认事项",
      {"app_no": "申请编号"})
def get_risk_review(app_no):
    app_obj, err = _load_application(app_no)
    if err:
        return {"ok": False, "data": None, "error": err}

    from ..workflows import WorkflowError, run

    ent = app_obj.enterprise
    payload = mask_sensitive({
        "app_no": app_obj.app_no,
        "product_code": app_obj.product_code,
        "enterprise_name": ent.ent_name if ent else "",
        "industry": ent.industry if ent else "",
        "apply_amount": app_obj.apply_amount,
        "apply_term_months": app_obj.apply_term_months,
        "purpose": app_obj.purpose or "",
        "materials": [{"material_type": m.material_type, "check_status": m.check_status,
                       "remark": m.remark or ""} for m in app_obj.materials],
    })
    try:
        mat = run("material_check", {"application": payload})["output"]
        payload["integrity_rate"] = mat["integrity_rate"]
        risk = run("risk_review", {"application": payload})["output"]
    except WorkflowError as exc:  # Workflow 失败要让 Agent 知道，方便降级
        return {"ok": False, "data": None, "error": f"预审 Workflow 执行失败：{exc}"}

    return {"ok": True, "error": "", "data": {
        "material": {"integrity_rate": mat["integrity_rate"], "grade": mat["grade"],
                     "missing": mat["missing"]},
        "risk": risk,
    }}


# ---------------- 工具四：检索知识库 ----------------
@tool("search_policy", "检索信贷政策 / 行业准入 / 材料规则 / 流程时效知识库，返回命中条目与出处编号",
      {"query": "自然语言问题"})
def search_policy(query):
    result = kb_retriever.search(query or "")
    return {"ok": True, "error": "", "data": result}


# ---------------- 工具五：按编号取知识条目 ----------------
@tool("get_policy_entry", "按知识库编号（如 KB-03）取完整条目，用于补充引用原文",
      {"kb_id": "知识库编号"})
def get_policy_entry(kb_id):
    entry = kb_retriever.get_entry(kb_id or "")
    if not entry:
        return {"ok": False, "data": None, "error": f"知识库中没有编号 {kb_id}"}
    return {"ok": True, "error": "", "data": entry}


def extract_app_no(text):
    """从问句里认出申请编号，比如"SQ20261020-003 的材料够吗"。"""
    m = APP_NO_PATTERN.search(text or "")
    return m.group(0).upper() if m else None
