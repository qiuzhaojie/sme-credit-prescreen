# -*- coding: utf-8 -*-
"""
终端演示脚本（不想开浏览器时，一条命令跑完三个场景）。

用法（项目根目录、venv 已激活）：
    python -m ai_assistant.demo

注意：需要业务库里有数据，先跑过 python seed_data.py。
"""
from app import app
from ai_assistant.agent import get_agent, list_agents

# 演示脚本：场景 id、问题、申请编号（None 表示不指定申请）
CASES = [
    ("credit_assistant", "SQ20261020-003 这笔申请的金额和期限是多少", None),
    ("credit_assistant", "这笔申请的材料还缺哪些", "SQ20261020-003"),
    ("credit_assistant", "这笔申请的风险情况怎么样", "SQ20261020-003"),
    ("policy_qa", "抵押率最高能到多少", None),
    ("policy_qa", "制造业准入政策是什么", None),
    ("policy_qa", "SQ20261020-003 的材料缺什么", "SQ20261020-003"),
    ("credit_assistant", "SQ20261020-003 能不能批，建议额度给多少", "SQ20261020-003"),
]


def line(ch="=", n=72):
    print(ch * n)


def main():
    line()
    print("智能助手演示（Mock 模型，不联网）")
    for a in list_agents():
        print(f"  · {a['name']}：{a['description']}")
    line()

    with app.app_context():
        for agent_id, question, app_no in CASES:
            result = get_agent(agent_id).run(
                question, context={"app_no": app_no} if app_no else {})

            print(f"\n【{result['agent_name']}】{question}")
            print("-" * 72)
            print(result["answer"])

            tools = "、".join(f"{t['tool']}{'✓' if t['ok'] else '✗'}" for t in result["tools_used"]) or "未调用"
            sources = "、".join(f"{e['source']}:{e['id']}" for e in result["evidence"]) or "无"
            print(f"\n置信度 {result['confidence']}（{result['confidence_level']}）"
                  f" | 工具 {tools} | 依据 {sources}")
            if result["human_review_items"]:
                for item in result["human_review_items"]:
                    print(f"  [{item['type']}] {item['text']}")

    line()
    print("演示结束。红线：AI 不判断能否准入、不给风险结论、不建议额度、不代替复核签署。")


if __name__ == "__main__":
    main()
