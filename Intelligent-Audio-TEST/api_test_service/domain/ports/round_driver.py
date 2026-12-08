# -*- coding: utf-8 -*-
"""轮次驱动 Port：一轮交互生命周期的抽象。

执行器只按固定顺序调用本契约，具体厂商协议与算法策略分别由
TransportDriver / AlgorithmPolicy 组合实现。一期仅定义契约，不接线。
"""
from __future__ import annotations

from typing import Any, Mapping, Protocol

from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
    RoundObservation,
)


class RoundDriver(Protocol):
    """轮次驱动契约。"""

    def initialize(self, case_context: Any) -> None:
        """用例执行前的连接/上下文准备。"""
        ...

    def build_plan(self, round_config: Mapping[str, Any],
                   session_state: Any = None) -> RoundExecutionPlan:
        """根据用例配置与会话状态生成本轮执行计划。"""
        ...

    def pre_process(self, round_context: Any,
                    plan: RoundExecutionPlan) -> None:
        """本轮发送前的准备（上下文、渲染参数等）。"""
        ...

    def send(self, round_context: Any, plan: RoundExecutionPlan) -> None:
        """发送本轮输入。"""
        ...

    def wait_for_start(self, round_context: Any,
                       plan: RoundExecutionPlan) -> None:
        """按计划等待模型开始回复；不需要等待时直接返回。"""
        ...

    def interrupt(self, round_context: Any,
                  plan: RoundExecutionPlan) -> None:
        """执行打断动作；不打断时为空实现。"""
        ...

    def wait_for_finish(self, round_context: Any,
                        plan: RoundExecutionPlan) -> None:
        """等待本轮结束或观察窗口结束。"""
        ...

    def collect(self, round_context: Any,
                plan: RoundExecutionPlan) -> RoundObservation:
        """采集本轮音频、事件与时间线事实。"""
        ...

    def post_process(self, round_context: Any,
                     observation: RoundObservation) -> None:
        """本轮收尾（上下文提交、状态复位等）。"""
        ...

    def teardown(self, case_context: Any) -> None:
        """用例结束后的连接/资源清理。"""
        ...
