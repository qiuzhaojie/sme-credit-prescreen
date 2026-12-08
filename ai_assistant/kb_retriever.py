# -*- coding: utf-8 -*-
"""
知识库检索：关键词加权匹配，先保证召回可靠，再谈回答质量。

为什么不用向量库：
  本项目的数据量只有 14 条，关键词 + 字面匹配足够用，
  而且不引入 embedding 依赖，离线环境也能跑。
  知识库扩大到几百条以上时，再把这里的 search() 换成向量检索即可，
  上层调用（Agent / Workflow）不用改。
"""
import json
import os
import re

KB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge_base")
KB_FILE = os.path.join(KB_DIR, "policy_kb.json")

# 低于这个分数视为"知识库没有收录"，用来挡住模型瞎编
MIN_SCORE = 3.0

_cache = None


def load_kb(path=KB_FILE):
    """读取知识库 JSON；默认文件会缓存，改文件后重新调用 load_kb(force=True) 即可。"""
    global _cache
    if path == KB_FILE and _cache is not None:
        return _cache

    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    for entry in data["entries"]:
        # 预先把标题、正文、关键词拼成一段小写文本，检索时算字面重合度用
        entry["_blob"] = (entry["title"] + entry["content"] + "".join(entry["keywords"])).lower()

    if path == KB_FILE:
        _cache = data
    return data


def reload_kb():
    """强制重新读文件（测试或热更新时用）。"""
    global _cache
    _cache = None
    return load_kb()


# 全角/半角标点和空白统一去掉，避免"T+3 时效"和"t+3时效"被当成两个问题
_PUNCT = re.compile(r"[\s，。、；：？！,.;:?!（）()【】\[\]“”\"'《》<>·\-—_/\\|]")


def _norm(text):
    return _PUNCT.sub("", str(text)).lower()


def _bigrams(text):
    """中文没有空格分词，用相邻两个字（二元组）做近似切分。"""
    s = _norm(text)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def search(query, top_k=3, min_score=MIN_SCORE):
    """
    检索知识库。

    返回结构（所有调用方都按这个结构取值，后面的 Agent / Workflow 共用）：
        {
          "found": True/False,        # 是否命中知识库
          "query": 原始问题,
          "results": [ {id, category, title, content, version, score, matched} ... ]
        }

    found=False 时，Agent 必须回答"知识库中未收录"，不能自己编。
    """
    data = load_kb()
    q = _norm(query)
    if not q:
        return {"found": False, "query": query, "results": []}

    q_grams = _bigrams(query)
    hits = []

    for entry in data["entries"]:
        score = 0.0
        matched = []

        # 1) 关键词命中：每个 +3 分（最主要的信号）
        for kw in entry["keywords"]:
            k = _norm(kw)
            if k and k in q:
                score += 3.0
                matched.append(kw)

        # 2) 标题整句命中：+4 分
        title = _norm(entry["title"])
        if title and (title in q or q in title):
            score += 4.0
            matched.append(entry["title"])

        # 3) 字面重合度：只做辅助，最多加 1.5 分，避免"授信"两个字就乱命中
        if q_grams:
            overlap = len(q_grams & _bigrams(entry["_blob"])) / len(q_grams)
            score += 1.5 * overlap

        if score >= min_score:
            hits.append({
                "id": entry["id"],
                "category": entry["category"],
                "title": entry["title"],
                "content": entry["content"],
                "version": entry["version"],
                "score": round(score, 2),
                "matched": matched,
            })

    hits.sort(key=lambda x: (-x["score"], x["id"]))
    return {"found": bool(hits), "query": query, "results": hits[:top_k]}


def get_entry(entry_id):
    """按编号取一条（Agent 引用出处时用）。找不到返回 None。"""
    for entry in load_kb()["entries"]:
        if entry["id"] == entry_id:
            return entry
    return None


def stats():
    """知识库概况，页面上可以显示"已收录 N 条政策"。"""
    data = load_kb()
    by_cat = {}
    for entry in data["entries"]:
        by_cat[entry["category"]] = by_cat.get(entry["category"], 0) + 1
    return {
        "version": data["meta"]["version"],
        "count": len(data["entries"]),
        "by_category": by_cat,
    }
