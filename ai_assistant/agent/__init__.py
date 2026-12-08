# -*- coding: utf-8 -*-
"""
Agent 包入口：页面和脚本只需要 from ai_assistant.agent import get_agent, list_agents。
"""
from .agents import AGENTS, get_agent, list_agents
from .runtime import AgentError, BaseAgent
from .tools import TOOL_REGISTRY, ToolError, ToolPermissionError, call_tool, list_tools

__all__ = [
    "get_agent", "list_agents", "AGENTS",
    "BaseAgent", "AgentError",
    "call_tool", "list_tools", "TOOL_REGISTRY", "ToolError", "ToolPermissionError",
]
