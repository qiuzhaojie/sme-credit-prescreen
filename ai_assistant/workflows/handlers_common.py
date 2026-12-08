# -*- coding: utf-8 -*-
"""
Workflow 公共步骤：多个 Workflow 共用的处理器放这里。

红线校验（red_line_guard）是所有 Workflow 的最后一步：
递归扫描输出结构，只要出现四个决策类字段中的任何一个，整个 Workflow 直接失败。
这样做的好处是——红线不依赖"提示词让模型别输出"，而是代码层面硬拦。
"""
from .engine import WorkflowError, step


@step("red_line_guard")
def red_line_guard(ctx, step_cfg):
    """红线校验：输出里一旦出现决策类字段，直接让整个 Workflow 失败。"""
    forbidden = set((step_cfg.get("config") or {}).get("forbidden") or [])
    if not forbidden:
        return

    def walk(node, path=""):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in forbidden:
                    raise WorkflowError(f"输出中出现禁止字段：{path}{k}")
                walk(v, f"{path}{k}.")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}].")

    walk(ctx["output"])
