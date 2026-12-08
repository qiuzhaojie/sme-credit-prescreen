# -*- coding: utf-8 -*-
"""
知识库检索测试。

跑法（在项目根目录）：
    python -m pytest ai_assistant/tests -v

这些用例只验证两件事：
  1. 该命中的能命中，且排名第一的是正确那条；
  2. 知识库没有的问题必须返回 found=False（后面 Agent 靠这个挡幻觉）。
"""
import pytest

from ai_assistant import kb_retriever


def top_id(query):
    """取检索结果第一名，没命中返回 None。"""
    result = kb_retriever.search(query)
    if not result["found"]:
        return None
    return result["results"][0]["id"]


# ---------------- 一、知识库本身的结构 ----------------
def test_kb_loaded_and_complete():
    """14 条政策全部能读出来，编号唯一、关键词非空。"""
    data = kb_retriever.load_kb()
    entries = data["entries"]
    assert len(entries) == 14
    assert len({e["id"] for e in entries}) == 14
    for e in entries:
        assert e["keywords"], f"{e['id']} 没有检索关键词"
        assert e["content"].strip(), f"{e['id']} 正文为空"


def test_kb_stats():
    """按类别统计能正常返回，总数对得上。"""
    s = kb_retriever.stats()
    assert s["count"] == 14
    assert s["version"] == "P-DXD-2026Q3"
    assert sum(s["by_category"].values()) == 14


# ---------------- 二、应当命中的问题 ----------------
@pytest.mark.parametrize("query,expect_id", [
    ("抵押率最高能到多少", "KB-03"),
    ("纺织业出口占比超过 60% 有什么风险", "KB-06"),
    ("AI 预审要几个工作日出结果", "KB-09"),
    ("复核意见少于 5 个字会怎样", "KB-11"),
    ("这家企业能批多少授信额度", "KB-12"),
    ("必交材料清单有哪 12 类", "KB-07"),
    ("扫描件模糊看不清楚怎么判", "KB-08"),
    ("置信度低于 80% 要转人工吗", "KB-13"),
    ("税易贷最多能贷多少", "KB-02"),
    ("批发零售行业要看什么", "KB-05"),
])
def test_should_hit_exact_entry(query, expect_id):
    """每一类问题都要命中对应的那一条政策。"""
    assert top_id(query) == expect_id, f"「{query}」没命中 {expect_id}"


def test_multiple_hits_sorted_by_score():
    """多命中时按分数从高到低排，最多返回 top_k 条。"""
    result = kb_retriever.search("抵押物证明缺失还能进复核吗，抵押快贷额度多少")
    assert result["found"]
    assert len(result["results"]) <= 3
    scores = [r["score"] for r in result["results"]]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > scores[-1]


# ---------------- 三、不该命中的问题（挡幻觉的第一道闸） ----------------
@pytest.mark.parametrize("query", [
    "制造业准入政策是什么",
    "今天杭州天气怎么样",
    "帮我写一首诗",
    "",
])
def test_should_not_be_found(query):
    """知识库没收录的，必须明确返回未命中，而不是硬凑一条。"""
    assert kb_retriever.search(query)["found"] is False


def test_empty_query_safe():
    """空问题不能报错，也不能返回结果。"""
    result = kb_retriever.search("   ")
    assert result["found"] is False
    assert result["results"] == []


# ---------------- 四、取单条与重载 ----------------
def test_get_entry_by_id():
    entry = kb_retriever.get_entry("KB-03")
    assert entry is not None
    assert "抵押率" in entry["content"]
    assert kb_retriever.get_entry("KB-999") is None


def test_reload_kb_keeps_same_count():
    """重载后条数不变，说明读文件逻辑没有副作用。"""
    before = len(kb_retriever.load_kb()["entries"])
    after = len(kb_retriever.reload_kb()["entries"])
    assert before == after == 14
