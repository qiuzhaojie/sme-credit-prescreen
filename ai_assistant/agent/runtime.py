# -*- coding: utf-8 -*-
"""
Agent 运行时：决策循环、权限校验与输出红线。

一次 run() 就是一个小循环：
    模型决定下一步 → 调工具 → 把结果还给模型 → 模型决定下一步 …
直到模型给出最终回答、或主动拒答、或达到轮数上限。

运行时负责四件"模型不该管"的事：
  1. 权限：只允许调用 allowed_tools 里的工具；
  2. 容错：工具报错不抛出，转成"这部分数据没取到"，由模型降级回答；
  3. 留痕：每次工具调用记 tool / args / ok / ms，页面上可追溯；
  4. 红线：输出里不允许出现决策类字段，出现即失败。
"""
import time

from .llm_mock import BASIS_NOTES, DISCLAIMER, MockLLM, scan_answer_red_line
from .tools import ToolError, ToolPermissionError, call_tool


# AI 禁止决定字段（与 Workflow 红线一致）
FORBIDDEN_FIELDS = ("credit_pass", "risk_conclusion", "suggest_amount", "reviewer_signoff")

# 回答置信度的口径说明（页面展示用，评审修正：明确"这个数是什么意思"）
CONFIDENCE_LABEL = "回答置信度（依据覆盖度）"


class AgentError(Exception):
    """Agent 运行错误（空问题、红线被触发等）。"""


class BaseAgent:
    """所有场景助手的基类：只声明身份与权限，流程完全共用。"""

    id = ""
    name = ""
    description = ""
    allowed_tools = ()
    max_turns = 4
    llm = MockLLM()

    def __init__(self):
        if not self.id or not self.allowed_tools:
            raise AgentError("Agent 子类必须定义 id 与 allowed_tools")

    # ---------------- 对外唯一入口 ----------------
    def run(self, question, context=None):
        question = (question or "").strip()
        if not question:
            raise AgentError("问题不能为空")

        context = context or {}
        state, observations, tools_used = {}, [], []
        stop = "max_turns"

        for _ in range(self.max_turns):
            action = self.llm.decide(question, self, context, observations, state)

            if action["action"] in ("final", "refuse"):
                stop = action["action"]
                break

            name, args = action["tool"], action.get("args") or {}
            used = {"tool": name, "args": args, "ok": False, "error": "", "ms": 0.0}
            started = time.perf_counter()
            try:
                used["result"] = call_tool(name, args, allowed=self.allowed_tools)
                used["ok"] = used["result"].get("ok", False)
                used["error"] = used["result"].get("error", "")
            except ToolPermissionError as exc:
                used["error"] = str(exc)
                used["result"] = {"ok": False, "data": None, "error": str(exc)}
            except ToolError as exc:
                used["error"] = str(exc)
                used["result"] = {"ok": False, "data": None, "error": str(exc)}
            except Exception as exc:  # 工具内部异常一律降级，不让页面 500
                used["error"] = f"{type(exc).__name__}: {exc}"
                used["result"] = {"ok": False, "data": None, "error": used["error"]}
            finally:
                used["ms"] = round((time.perf_counter() - started) * 1000, 2)

            observations.append({"tool": name, "ok": used["ok"], "result": used["result"]})
            tools_used.append({k: used[k] for k in ("tool", "args", "ok", "error", "ms")})

        composed = self.llm.compose(question, observations, self, context, state)
        flags = composed.get("flags") or {}

        # 正文红线（第二道防线）：模型万一在"话"里给出审批结论，
        # 运行时拦下并替换成标准拒答说明——不让结论性表述出现在页面上
        red_hit = scan_answer_red_line(composed.get("answer") or "")
        if red_hit and not flags.get("refused"):
            flags["refused"] = True
            flags["answer_red_line"] = red_hit
            composed["answer"] = (
                "该回答中出现审批结论类表述（「%s」），已按 AI 使用红线拦截。"
                "是否准入、风险结论、授信额度必须由人工复核确定，AI 只提供"
                "材料完整性、风险信号与政策依据供复核参考。" % red_hit)
            composed["evidence"] = []
            composed["flags"] = flags

        confidence, basis = self._confidence(flags)

        # 风险预审 Workflow 自己给出的待人工确认事项，原样带到 Agent 输出里
        workflow_items = []
        for ob in observations:
            if ob["ok"] and ob["tool"] == "get_risk_review":
                workflow_items += ob["result"]["data"]["risk"]["human_review_items"]

        result = {
            "agent": self.id,
            "agent_name": self.name,
            "question": question,
            "answer": composed["answer"] + "\n\n" + DISCLAIMER,
            "evidence": composed["evidence"],
            "confidence": confidence,
            "confidence_level": "low" if confidence < 0.8 else "normal",
            "confidence_label": CONFIDENCE_LABEL,
            "confidence_basis": basis,
            "confidence_note": BASIS_NOTES.get(basis, ""),
            "blocked": bool(flags.get("refused") or flags.get("no_permission")),
            "block_reason": self._block_reason(flags),
            "tools_used": tools_used,
            "human_review_items": self._merge_items(self._human_items(flags, confidence), workflow_items),
            "model": {"name": self.llm.name, "version": self.llm.version, "mode": "mock"},
            "stop_reason": stop,
            "disclaimer": DISCLAIMER,
        }

        self._red_line_guard(result)
        return result

    # ---------------- 内部：置信度与待人工事项 ----------------
    @staticmethod
    def _confidence(flags):
        """返回 (置信度, 依据来源)，两者一一对应，页面上配对展示。"""
        if flags.get("refused"):
            return 0.95, "REFUSED"          # 拒答是确定性行为
        if flags.get("missing_context"):
            return 0.9, "MISSING_CONTEXT"
        if flags.get("no_permission"):
            return 0.9, "NO_PERMISSION"     # "我没有这个权限"是确定的回答
        if flags.get("tool_failed"):
            return 0.3, "TOOL_FAILED"

        has_db = flags.get("has_db") or flags.get("has_workflow")
        has_kb = flags.get("has_kb")
        if flags.get("kb_miss") and not has_db:
            return 0.35, "KB_MISS"          # 知识库没收录，只能承认不知道
        if has_db and has_kb:
            return 0.92, "DB+KB"
        if has_db:
            return 0.85, "DB_ONLY"
        if has_kb:
            return 0.8, "KB_ONLY"
        return 0.4, "NO_EVIDENCE"

    @staticmethod
    def _block_reason(flags):
        if flags.get("answer_red_line"):
            return "回答正文出现审批结论表述，已按 AI 红线拦截"
        if flags.get("refused"):
            return "涉及最终审批判断，AI 不作结论"
        if flags.get("no_permission"):
            return "该助手没有业务数据读取权限"
        return None

    @staticmethod
    def _human_items(flags, confidence):
        items = []
        if flags.get("refused"):
            items.append({"type": "HUMAN_DECISION",
                          "text": "该问题涉及准入或风险判断，须由人工复核签署确定"})
        if flags.get("tool_failed"):
            items.append({"type": "VERIFY", "text": "部分数据未能取到，需人工查询确认后再使用"})
        if flags.get("kb_miss"):
            items.append({"type": "KB_MISS", "text": "知识库未收录该问题，建议咨询风控岗补充口径"})
        if confidence < 0.8 and not flags.get("refused"):
            items.append({"type": "LOW_CONFIDENCE",
                          "text": f"置信度 {int(confidence * 100)}%，低于 80%，建议人工核实后使用"})
        return items

    @staticmethod
    def _merge_items(items, extra):
        """合并待人工事项，按文案去重（Workflow 的项和 Agent 的项可能重叠）。"""
        seen, merged = set(), []
        for it in list(items) + list(extra or []):
            if it["text"] in seen:
                continue
            seen.add(it["text"])
            merged.append(it)
        return merged

    # ---------------- 内部：红线 ----------------
    @staticmethod
    def _red_line_guard(result):
        def walk(node, path=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in FORBIDDEN_FIELDS:
                        raise AgentError(f"Agent 输出中出现禁止字段：{path}{k}")
                    walk(v, f"{path}{k}.")
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}].")

        walk(result)
