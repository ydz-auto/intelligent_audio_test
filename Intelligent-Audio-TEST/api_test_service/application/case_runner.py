# -*- coding: utf-8 -*-
"""用例级轮次循环（API / Realtime 共用）。

固定模板：``initialize`` → 逐轮
``build_plan → pre_process → send → wait_for_start → interrupt →
wait_for_finish → collect → post_process`` → ``teardown``。

驱动只描述「一轮怎么跑」；上下文构造、进度前置与结果落库由执行器经
``CaseRunHooks`` 注入。``success`` 只表示流程是否跑完（completed/failed），
拒识/打断是否达标由评估维度基于音频与事件判定。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from api_test_service.domain.value_objects.round_execution_plan import (
    RoundExecutionPlan,
    RoundObservation,
)


def run_round_sequence(driver: Any, round_context: Any,
                       plan: RoundExecutionPlan) -> RoundObservation:
    """一轮的固定时序：执行器不关心厂商报文与算法策略。"""
    state = getattr(round_context, 'state', None)
    if isinstance(state, dict):
        state.setdefault('start_time', time.time())
    driver.pre_process(round_context, plan)
    driver.send(round_context, plan)
    driver.wait_for_start(round_context, plan)
    driver.interrupt(round_context, plan)
    driver.wait_for_finish(round_context, plan)
    observation = driver.collect(round_context, plan)
    driver.post_process(round_context, observation)
    return observation


def observation_to_result(observation: RoundObservation) -> Dict[str, Any]:
    """轮次事实 → 结果骨架（驱动可在 metadata['result'] 里给出完整字段）。"""
    result = (observation.metadata or {}).get('result')
    if isinstance(result, dict):
        return result
    return {
        'round_number': observation.round_number,
        'success': observation.success,
        'skipped': observation.skipped,
        'error': observation.error,
    }


@dataclass
class CaseRunHooks:
    """执行器侧钩子：通用轮次循环与具体落库解耦。"""

    # (round_idx, round_config, round_number, plan, state) -> 轮次上下文
    create_context: Callable[..., Any]
    # (ctx, result, observation) -> 最终 result（observation 异常路径为 None）
    finalize: Callable[..., Optional[Dict[str, Any]]]
    # (round_idx, round_config, round_number) -> None（进度/日志等前置）
    before_round: Optional[Callable[..., None]] = None
    # (ctx, round_number, exc) -> None（异常日志）
    on_error: Optional[Callable[..., None]] = None
    # () -> bool（用例被移除等终止条件）
    should_stop: Optional[Callable[[], bool]] = None
    # 跨轮可变状态（如 pending_reply）
    state: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CaseRunResult:
    """用例级轮次循环产出。"""

    results: List[Dict[str, Any]] = field(default_factory=list)
    all_success: bool = True
    stopped: bool = False


class CaseRunner:
    """用例级轮次循环：只编排流程，不解释业务字段。"""

    def __init__(self, driver: Any):
        self._driver = driver

    def run_case(self, rounds, *, hooks: CaseRunHooks,
                 case_context: Any = None) -> CaseRunResult:
        outcome = CaseRunResult()
        self._driver.initialize(case_context)
        try:
            for round_idx, round_config in enumerate(rounds or []):
                if not isinstance(round_config, dict):
                    continue
                if hooks.should_stop is not None and hooks.should_stop():
                    outcome.stopped = True
                    break
                round_number = round_config.get('round_number', round_idx + 1)
                if hooks.before_round is not None:
                    hooks.before_round(round_idx, round_config, round_number)
                plan = self._driver.build_plan(round_config, hooks.state)
                ctx = hooks.create_context(
                    round_idx, round_config, round_number, plan, hooks.state)
                observation: Optional[RoundObservation] = None
                try:
                    observation = run_round_sequence(self._driver, ctx, plan)
                    result = observation_to_result(observation)
                except Exception as exc:   # 轮次失败收敛，不中断整条用例
                    if hooks.on_error is not None:
                        hooks.on_error(ctx, round_number, exc)
                    result = {'round_number': round_number,
                              'success': False, 'error': str(exc)}
                result.setdefault('round_number', round_number)
                finalized = hooks.finalize(ctx, result, observation)
                if isinstance(finalized, dict):
                    result = finalized
                if result.get('success') is False or result.get('error'):
                    outcome.all_success = False
                outcome.results.append(result)
        finally:
            self._driver.teardown(case_context)
        return outcome
