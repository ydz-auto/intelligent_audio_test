# -*- coding: utf-8 -*-
"""RoundExecutionPlan 单测：计划映射与轮次模式判定。

验证执行器不再自行解释 timing / is_reject / play_during_reply；
计划统一由 ``RoundExecutionPlan`` 值对象承载，旧 dict 兼容层已删除。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from api_test_service.core.realtime_session_executor import RealtimeSessionExecutor
from api_test_service.domain.services.voice_llm_round_plan_builder import (
    build_voice_llm_round_plan,
)


class TestVoiceLlmRoundPlanBuilder:
    def test_flat_reject_round_keeps_silence_expectation(self):
        plan = build_voice_llm_round_plan({
            'timing': 'response',
            'is_reject': 'true',
        })

        assert plan.timing == 'response'
        assert plan.is_reject is True
        assert plan.play_during_reply is True
        assert plan.wait_prev_reply is False
        assert plan.expect_reply is False
        assert plan.mode == 'interruption'

    def test_algorithm_params_are_flattened(self):
        plan = build_voice_llm_round_plan({
            'algorithm_params': [
                {'field_code': 'timing', 'field_value': 'silence'},
                {'field_code': 'is_reject', 'field_value': 1},
            ],
        })

        assert plan.timing == 'silence'
        assert plan.is_reject is True
        assert plan.play_during_reply is False
        assert plan.wait_prev_reply is True
        assert plan.expect_reply is False
        assert plan.mode == 'normal'

    def test_flat_config_overrides_algorithm_params(self):
        plan = build_voice_llm_round_plan({
            'timing': 'response',
            'algorithm_params': [
                {'field_code': 'timing', 'field_value': 'silence'},
            ],
        })

        assert plan.timing == 'response'
        assert plan.play_during_reply is True


class _ModeClient:
    def __init__(self, mode):
        self._mode = mode

    def resolve_round_mode(self, round_config):
        return self._mode


class TestRoundModeResolution:
    def test_plan_play_during_reply_forces_interruption(self):
        plan = build_voice_llm_round_plan({'timing': 'response'})

        assert RealtimeSessionExecutor._resolve_round_mode(
            _ModeClient('normal'), {}, plan) == 'interruption'

    def test_pending_reply_with_interrupt_mode_is_interruption(self):
        assert RealtimeSessionExecutor._resolve_round_mode(
            _ModeClient('interruption'), {}, None,
            prev_reply_pending=True) == 'interruption'

    def test_plain_round_is_normal(self):
        assert RealtimeSessionExecutor._resolve_round_mode(
            _ModeClient('normal'), {}, None) == 'normal'
