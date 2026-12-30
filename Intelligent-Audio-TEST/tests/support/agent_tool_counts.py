# -*- coding: utf-8 -*-
"""Agent 工具注册表数量冻结快照（唯一硬编码点）。

计数与共享注册表的逐项一致性由 ``tests/unit/agent/test_int2453_agent_tools.py``
（按注册表逐项核对）守卫；其余测试与评测用例统一从这里导入，禁止再散落
硬编码 207/208/31/32 等字面量（见 tests/unit/infra/test_hygiene_guards.py）。
新增 / 删除工具时只改本文件与注册表/文档三处。
"""
MCP_TOOL_COUNT = 208
INTENT_TOOL_COUNT = 32
