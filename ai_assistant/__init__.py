# -*- coding: utf-8 -*-
"""
智能助手层：在业务系统之上"加脑子和工具"，不改动原有业务代码。

目录规划（本阶段逐步填充）：
  knowledge_base/   知识库（政策、材料规则、治理红线），纯 JSON 文件，可直接复用
  kb_retriever.py   知识库检索（关键词 + 字面匹配，不依赖向量库）
  tools.py          工具集（查申请 / 查材料 / 查政策 / 查风险报告）—— 后续步骤
  workflows/        Workflow 配置（材料完整性检查、AI 风险预审）—— 后续步骤
  agents/           Agent 场景（授信助手、政策问答、风控预审助手）—— 后续步骤
"""

__all__ = ["kb_retriever"]
