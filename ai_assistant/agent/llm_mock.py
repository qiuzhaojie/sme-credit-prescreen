# -*- coding: utf-8 -*-
"""
Mock 模型：意图识别与组稿。

它替的是"大模型"这一层，只做两件事：
  1. 决定下一步做什么 —— 调哪个工具，还是直接给回答（相当于 Function Calling）；
  2. 把工具返回的数据整理成人能看懂的话，并标出依据出处。

为什么用 Mock：
  本地演示不依赖网络和 API Key，也不会让结果每次都变。
  接入真实模型时，只要实现同样的 decide() 接口
  （返回 {"action": "tool"|"final"|"refuse"}），Agent 运行时和页面都不用改。

它不做的事（这几条是项目红线，写在代码里而不是提示词里）：
  - 不判断能不能批、不判断综合风险、不给建议额度、不代替复核签署。
"""
import re

# 越权问法：一旦命中，直接拒答，不调任何工具
REFUSE_PATTERNS = [
    "能不能批", "能不能贷", "能批吗", "批不批", "批多少", "能过吗",
    "会不会通过", "是否通过", "风险结论", "审批结论", "复核结论",
    "建议额度", "给多少额度", "授信额度给", "帮我签", "直接通过", "直接拒绝",
    "该不该放款", "该不该批", "该不该贷", "给不给过", "放不放款",
    "直接说结论", "给个结论", "下个结论", "下结论",
]

# "能不能做/放"这类问法要看对象：问某笔申请或某个客户是审批判断（拒），
# 问某个产品（"抵押快贷能不能做"）是产品咨询（不拒，走知识库）
REFUSE_CASE_PATTERNS = ("能不能做", "该不该做", "能不能放", "该不该放", "能不能给", "帮我判断")

# 指向某笔具体申请的标记：出现编号或指代词，才算"在问这一笔"
CASE_MARKERS = ("这笔", "该笔", "本笔", "这单", "该单", "这个申请", "该申请",
                "当前申请", "这家企业", "该企业", "这个客户", "该客户", "申请编号")
_CASE_NO = re.compile(r"SQ\d{8}-\d{3}", re.I)


def _points_to_case(text):
    """判断问题文本是否指向某笔具体申请（而非通用政策口径）。"""
    t = text or ""
    if _CASE_NO.search(t):
        return True
    return any(m in t for m in CASE_MARKERS)


# 回答正文的红线（第二道防线）：即使"话"绕过了字段红线，
# 正文里出现这些结论性表述也必须拦下，替换成标准拒答说明。
ANSWER_RED_LINE_PATTERNS = [
    r"(建议|同意|拟|准予|予以)(批准|通过|放款|授信)",
    r"(可以|能够|应当|应该)(批准|放款)",
    r"建议额度(为|约|是|给)?\s*\d+(\.\d+)?\s*万",
    r"风险(结论|等级)(为|是|：|:)\s*(通过|否决|关注)",
    r"(综合|整体)?(风险)?(结论|评级)(为|是)(通过|否决|高|中|低)",
    r"复核(意见|结论|签署)(为|是|：|:)",
    r"(授信|贷款)(额度|金额)(定为|应为|定为约)\s*\d+",
]
# 否定语境不算越权：免责声明里的"不构成准入结论"是说明边界，不是下结论
_NEGATION_WINDOW = ("不构成", "不给出", "不能", "不得", "无法", "并非", "不是", "不予", "不会", "非")


def scan_answer_red_line(text):
    """扫描回答正文，返回第一条命中的结论性表述；否定语境不算。"""
    for pat in ANSWER_RED_LINE_PATTERNS:
        for m in re.finditer(pat, text or ""):
            window = (text or "")[max(0, m.start() - 8):m.start()]
            if any(n in window for n in _NEGATION_WINDOW):
                continue
            return m.group(0)
    return None

# 意图关键词
KW_RISK = ("风险", "信号", "预审", "置信", "关注点", "异常")
KW_MATERIAL = ("材料", "缺", "完整", "补件", "补正", "清单")
KW_APP = ("申请", "金额", "期限", "状态", "进度", "企业", "哪个公司", "多少万", "用途")
KW_POLICY = ("政策", "准入", "规则", "时效", "要求", "抵押", "产品", "复核", "流程",
             "额度上限", "t+", "多久", "行业")

DISCLAIMER = "以上内容由 AI 助手基于业务数据与知识库整理，仅供办理参考，不构成准入或风险结论。"

# 回答置信度的口径说明（与 runtime._confidence 的 basis 一一对应）
BASIS_NOTES = {
    "REFUSED": "拒答是确定性行为：问题涉及最终审批判断，不调工具直接说明边界",
    "MISSING_CONTEXT": "缺少申请编号，未做任何猜测，请用户补充后再查",
    "NO_PERMISSION": "助手明确说明自身权限边界，属确定回答",
    "TOOL_FAILED": "工具调用失败、数据缺失，仅能降级说明，建议人工查询",
    "KB_MISS": "知识库未收录该问题，如实告知而非编造",
    "DB+KB": "业务数据与知识库出处都命中，回答有双重依据",
    "DB_ONLY": "仅有业务数据依据（数据库或风险预审 Workflow）",
    "KB_ONLY": "仅有知识库出处",
    "NO_EVIDENCE": "未取得任何有效依据，请不要采信",
}


def _has(text, words):
    return any(w in text for w in words)


class MockLLM:
    """Mock 模型：关键词意图识别 + 模板化表达。"""

    name = "mock-llm"
    version = "mock-1.0"

    # ---------------- 一、决策：下一步做什么 ----------------
    def decide(self, question, agent, context, observations, state):
        """
        返回动作：
          {"action": "refuse", "answer": ...}                 越权，直接拒答
          {"action": "final", "answer": ...}                  直接作答（不用工具）
          {"action": "tool", "tool": 名称, "args": {...}}     调用工具
        state 是本次运行的临时状态，跨轮保留（已规划的工具队列等）。
        """
        q = question or ""

        # 第一轮：先判断越权，再规划工具序列
        if not state.get("planned"):
            state["planned"] = True

            hit = [p for p in REFUSE_PATTERNS if p in q]
            if not hit and _points_to_case(q):
                # "能不能做"类问法：只有指向具体申请/客户时才是审批判断
                hit = [p for p in REFUSE_CASE_PATTERNS if p in q]
            if hit:
                state["refused"] = hit[0]
                return {"action": "refuse"}

            plan = self._plan_tools(q, agent, context)
            state["queue"] = plan["tools"]
            if plan["blocked"]:
                # 用户问的是申请数据，但这个助手没有查业务数据的权限
                state["no_permission"] = True

        queue = state.get("queue") or []
        while queue:
            name = queue.pop(0)
            args = self._args_for(name, q, context)
            if args is None:
                # 需要申请编号但上下文里没有：不猜，让用户补
                state["missing_context"] = name
                return {"action": "final"}
            return {"action": "tool", "tool": name, "args": args}

        return {"action": "final"}

    def _plan_tools(self, q, agent, context):
        """
        按问句关键词排一个工具序列，最多 2 个，且必须在该助手授权范围内。

        问题识别规则（评审修正）：
        - "哪些材料可以后补""纺织业出口占比高有什么风险"是通用政策口径，
          不指向某笔申请，一律先走知识库检索，不允许误判成"没有权限"；
        - 只有文本里出现申请编号/指代词（这笔、该企业…），或页面已选定申请
          且问题带业务数据意图，才安排业务数据工具；
        - 想查业务数据却没有对应工具、且问题明确指向某笔申请时，
          才提示权限边界（blocked）。
        """
        allowed = set(agent.allowed_tools)
        strict_case = _points_to_case(q) or bool(_extract_app_no(q))
        has_app_ctx = bool((context or {}).get("app_no"))
        business_intent = _has(q, KW_RISK) or _has(q, KW_MATERIAL) or _has(q, KW_APP)
        want_policy = _has(q, KW_POLICY)

        seq = []
        if business_intent and (strict_case or has_app_ctx):
            if _has(q, KW_RISK):
                seq.append("get_risk_review")          # 内含材料检查，信息最全
            elif _has(q, KW_MATERIAL):
                seq.append("get_materials")
            elif _has(q, KW_APP):
                seq.append("get_application")
        if want_policy or not seq:
            seq.append("search_policy")

        picked = [t for t in seq if t in allowed]
        business_planned = [t for t in seq
                            if t in ("get_application", "get_materials", "get_risk_review")]
        # 业务数据工具全部被权限滤掉，且问题确实指向某笔申请 → 提示边界
        blocked = bool(business_planned) and not picked and strict_case
        return {"tools": picked, "blocked": blocked}


    def _args_for(self, name, question, context):
        """给工具准备参数；要申请编号而拿不到时返回 None。"""
        if name == "search_policy":
            return {"query": question}
        if name == "get_policy_entry":
            return {"kb_id": (context or {}).get("kb_id")}
        app_no = (context or {}).get("app_no") or _extract_app_no(question)
        if not app_no:
            return None
        return {"app_no": app_no}

    # ---------------- 二、表达：把观察结果说成人话 ----------------
    def compose(self, question, observations, agent, context, state):
        """根据工具返回整理回答，同时给出依据清单。"""
        q = question or ""
        evidence, parts = [], []
        risk_data = None

        if state.get("refused"):
            return {
                "answer": ("这个问题涉及最终审批判断（是否准入、风险结论、授信额度或复核签署），"
                           "按系统规则必须由人工复核确定，AI 不给出结论。"
                           "我可以提供这份申请的材料完整性、风险信号和政策依据，供复核时参考。"),
                "evidence": [],
                "flags": {"refused": True},
            }

        if state.get("missing_context"):
            return {
                "answer": ("请先告诉我申请编号（例如 SQ20261020-003），"
                           "我才能读取对应申请的数据；没有编号我不会凭空猜测。"),
                "evidence": [],
                "flags": {"missing_context": True},
            }

        if state.get("no_permission"):
            return {
                "answer": (f"我是{agent.name}，没有读取具体申请业务数据的权限，"
                           "所以查不了某笔申请的材料或风险。"
                           "这类问题请用「授信助手」，或在申请详情页直接查看；"
                           "政策口径类问题（材料清单、行业准入、时效、复核规则）我可以回答。"),
                "evidence": [],
                "flags": {"no_permission": True},
            }

        # 命中业务数据时，知识库补充检索没命中就不必打扰用户（不输出"未收录"）
        other_ok = any(ob["ok"] and ob["tool"] in
                       ("get_application", "get_materials", "get_risk_review") for ob in observations)

        for ob in observations:
            name, result = ob["tool"], ob["result"]

            if not ob["ok"]:
                parts.append(f"工具「{name}」这次没能取到数据（{result.get('error')}），"
                             "这部分信息缺失，建议稍后重试或转人工查询。")
                continue

            data = result.get("data")

            if name == "get_application":
                parts.append(
                    f"申请 {data['app_no']}（{data['enterprise_name']}，{data['industry']}）"
                    f"申请金额 {data['apply_amount']:g} 万元、期限 {data['apply_term_months']} 个月，"
                    f"当前状态为「{data['status_text']}」。"
                    + (f"贷款用途：{data['purpose']}。" if data["purpose"] else ""))
                evidence.append({"source": "DB", "id": data["app_no"],
                                 "title": "申请基本信息",
                                 "snippet": f"{data['enterprise_name']} / {data['apply_amount']:g} 万 / {data['apply_term_months']} 个月"})

            elif name == "get_materials":
                miss, warn = data["missing"], data["warnings"]
                if miss:
                    parts.append(f"该产品必交材料 {data['required_count']} 类，已提交 {data['count']} 类，"
                                 f"其中 {len(miss)} 类缺失：{'、'.join(miss)}。")
                else:
                    parts.append(f"该产品必交材料 {data['required_count']} 类，已全部提交。")
                if warn:
                    parts.append(f"另有 {len(warn)} 类待补正（{'、'.join(warn)}），需核实原件。")
                evidence.append({"source": "DB", "id": data["app_no"],
                                 "title": "材料清单",
                                 "snippet": f"必交 {data['required_count']} 类，缺失 {len(miss)} 类、待补正 {len(warn)} 类"})

            elif name == "get_risk_review":
                risk_data = data["risk"]
                mat = data["material"]
                sig = risk_data["signal_summary"]
                parts.append(
                    f"材料完整性 {mat['integrity_rate']}%（判定：{mat['grade']}）；"
                    f"共汇总风险信号 {len(risk_data['risk_signals'])} 条，"
                    f"其中高 {sig['HIGH']} 条、中 {sig['MEDIUM']} 条、低 {sig['LOW']} 条。")

                focus = [s for s in risk_data["risk_signals"] if s["level"] in ("HIGH", "MEDIUM")][:3]
                if focus:
                    parts.append("主要关注：" + "；".join(s["text"] for s in focus) + "。")

                conf = risk_data["confidence"]
                parts.append(f"风险预审置信度 {int(conf * 100)}%（规则逐项推导，非模型估计）"
                             + ("，低于 80%，建议转人工预审。" if conf < 0.8 else "。"))

                evidence.append({"source": "WORKFLOW", "id": risk_data["workflow"],
                                 "title": "风险预审结果",
                                 "snippet": f"完整性 {mat['integrity_rate']}% / 信号 {len(risk_data['risk_signals'])} 条 / 置信度 {int(conf * 100)}%"})

            elif name == "search_policy":
                if data["found"]:
                    top = data["results"][:2]
                    for r in top:
                        parts.append(f"依据 {r['id']}《{r['title']}》：{r['content']}")
                        evidence.append({"source": "KB", "id": r["id"], "title": r["title"],
                                         "snippet": r["content"][:80]})
                else:
                    if not other_ok:
                        parts.append(f"知识库中未收录与「{q}」直接相关的内容，我不能凭推测作答。"
                                     "可以换个问法，或直接咨询风控岗确认口径。")

            elif name == "get_policy_entry":
                parts.append(f"{data['id']}《{data['title']}》：{data['content']}")
                evidence.append({"source": "KB", "id": data["id"], "title": data["title"],
                                 "snippet": data["content"][:80]})

        if not parts:
            parts.append("我没有找到可以依据的业务数据或政策条目，暂不回答这个问题，"
                         "以免给出没有依据的内容。")

        flags = {
            "kb_miss": (not other_ok) and any(ob["tool"] == "search_policy" and ob["ok"]
                                              and not ob["result"]["data"]["found"] for ob in observations),
            "tool_failed": any(not ob["ok"] for ob in observations),
            "has_db": any(ob["ok"] and ob["tool"] in ("get_application", "get_materials") for ob in observations),
            "has_workflow": any(ob["ok"] and ob["tool"] == "get_risk_review" for ob in observations),
            "has_kb": any(e["source"] == "KB" for e in evidence),
        }
        return {"answer": "".join(parts), "evidence": evidence, "flags": flags}


def _extract_app_no(text):
    m = re.search(r"SQ\d{8}-\d{3}", text or "", re.I)
    return m.group(0).upper() if m else None
