# -*- coding: utf-8 -*-
"""
Workflow 执行器：按 JSON 步骤定义顺序执行。

设计原则：
  1. 执行器只认配置，不认业务 —— 步骤顺序、每步参数都写在 json 里；
  2. 每类步骤的实现放在 handlers_*.py，用 @step("类型名") 注册；
  3. 每步都记 trace（耗时、成功/失败），页面上可以直接展示"这一步花了多久"；
  4. 步骤抛异常就整体失败并带出是哪一步 —— 便于降级演示，不吞错。
"""
import json
import os
import time

WF_DIR = os.path.dirname(os.path.abspath(__file__))


class WorkflowError(Exception):
    """Workflow 运行时错误（缺输入、规则不匹配等）。"""


class ConfigError(WorkflowError):
    """Workflow 配置本身有问题（缺字段、步骤类型未注册）。"""


# 步骤类型 -> 处理函数；由 handlers_*.py 注册
HANDLERS = {}


def step(step_type):
    """装饰器：把一个函数注册成某种步骤类型。"""
    def decorator(fn):
        HANDLERS[step_type] = fn
        return fn
    return decorator


def _ensure_handlers():
    """延迟导入，避免 engine 与 handlers 互相 import 形成循环。

    新增 Workflow 时在这里加一行 import 即可，执行器本身不用改。
    """
    if not HANDLERS:
        from . import handlers_common  # noqa: F401
        from . import handlers_material  # noqa: F401
        from . import handlers_risk  # noqa: F401


def load_workflow(name):
    """按名称或路径读 Workflow 配置。"""
    _ensure_handlers()
    path = str(name)
    if not path.endswith(".json"):
        path = os.path.join(WF_DIR, path + ".json")
    if not os.path.exists(path):
        raise ConfigError(f"Workflow 配置不存在：{path}")

    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)

    validate(cfg)
    return cfg


def validate(cfg):
    """配置自检：缺字段、空步骤、未注册的步骤类型、重复步骤 id，都直接报出来。"""
    for key in ("id", "name", "steps"):
        if key not in cfg:
            raise ConfigError(f"Workflow 配置缺少字段：{key}")

    steps = cfg["steps"]
    if not isinstance(steps, list) or not steps:
        raise ConfigError("Workflow 至少要有一个步骤")

    seen = set()
    for s in steps:
        if "id" not in s or "type" not in s:
            raise ConfigError("每个步骤都要有 id 和 type")
        if s["id"] in seen:
            raise ConfigError(f"步骤 id 重复：{s['id']}")
        seen.add(s["id"])
        if s["type"] not in HANDLERS:
            raise ConfigError(f"未注册的步骤类型：{s['type']}")


def run(workflow, inputs=None):
    """
    执行 Workflow。

    workflow 可以是配置名（"material_check"）、配置路径，或已经读出来的 dict；
    inputs 是步骤要用的输入数据，例如 {"application": {...}}。

    返回：
        {"workflow": id, "version": 版本, "output": 结构化结果, "trace": [每步耗时]}
    """
    _ensure_handlers()
    cfg = workflow if isinstance(workflow, dict) else load_workflow(workflow)
    validate(cfg)

    ctx = {"inputs": inputs or {}, "state": {}, "output": None, "workflow": cfg}
    trace = []

    for s in cfg["steps"]:
        started = time.perf_counter()
        try:
            HANDLERS[s["type"]](ctx, s)
        except Exception as exc:  # 任何一步出错都带上步骤信息抛出
            trace.append({
                "step": s["id"],
                "name": s.get("name", s["type"]),
                "status": "FAILED",
                "error": str(exc),
                "ms": round((time.perf_counter() - started) * 1000, 2),
            })
            raise WorkflowError(f"步骤 {s['id']}（{s.get('name', s['type'])}）执行失败：{exc}") from exc

        trace.append({
            "step": s["id"],
            "name": s.get("name", s["type"]),
            "status": "OK",
            "ms": round((time.perf_counter() - started) * 1000, 2),
        })

    return {
        "workflow": cfg["id"],
        "version": cfg.get("version"),
        "output": ctx["output"],
        "trace": trace,
    }
