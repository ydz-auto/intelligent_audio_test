# -*- coding: utf-8 -*-
"""API（请求-响应）轮次驱动：一轮 = 发一次请求并产出结果事实。

时序编排由 ``CaseRunner`` 统一驱动；本驱动只把「发请求」映射到
``RoundDriver`` 契约，会话历史/结果落库仍由执行器钩子负责。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict

from api_test_service.domain.services.voice_llm_round_plan_builder import (
    build_voice_llm_round_plan,
)
from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
    RoundObservation,
)


@dataclass
class ApiRoundContext:
    """一次 API 轮次请求的上下文。"""

    round_config: Dict[str, Any]
    round_number: int
    total_rounds: int
    state: Dict[str, Any] = field(default_factory=dict)


class ApiRoundDriver:
    """单轮请求驱动：send 产出结果，collect 只做事实搬运。"""

    def __init__(self, send_round: Callable[[Dict[str, Any], int, int],
                                            Dict[str, Any]]):
        self._send_round = send_round

    def initialize(self, case_context: Any) -> None:
        """会话由执行器建立，驱动无额外初始化。"""

    def build_plan(self, round_config: Dict[str, Any],
                   session_state: Any = None) -> RoundExecutionPlan:
        return build_voice_llm_round_plan(round_config)

    def pre_process(self, round_context: ApiRoundContext,
                    plan: RoundExecutionPlan) -> None:
        """请求组装在 send 内完成，无独立前置。"""

    def send(self, round_context: ApiRoundContext,
             plan: RoundExecutionPlan) -> None:
        round_context.state['result'] = self._send_round(
            round_context.round_config, round_context.round_number,
            round_context.total_rounds)

    def wait_for_start(self, round_context: ApiRoundContext,
                       plan: RoundExecutionPlan) -> None:
        """请求-响应无流式开口概念。"""

    def interrupt(self, round_context: ApiRoundContext,
                  plan: RoundExecutionPlan) -> None:
        """请求-响应无打断动作。"""

    def wait_for_finish(self, round_context: ApiRoundContext,
                        plan: RoundExecutionPlan) -> None:
        """响应在 send 内同步返回，无需等待。"""

    def collect(self, round_context: ApiRoundContext,
                plan: RoundExecutionPlan) -> RoundObservation:
        result = round_context.state.get('result') or {}
        success = bool(result) and not result.get('error') \
            and result.get('success', True) is not False
        return RoundObservation(
            round_number=round_context.round_number, success=success,
            error=str(result.get('error') or ''),
            metadata={'result': result})

    def post_process(self, round_context: ApiRoundContext,
                     observation: RoundObservation) -> None:
        """会话历史与落库由执行器钩子统一处理。"""

    def teardown(self, case_context: Any) -> None:
        """会话由执行器关闭，驱动无额外清理。"""
