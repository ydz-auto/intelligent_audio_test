# -*- coding: utf-8 -*-
"""RoundExecutionPlan 一期单测：计划映射与旧 dict 兼容。

验证执行器不再自行解释 timing / is_reject / play_during_reply，
同时 ``_round_play_plan`` 返回结构保持不变。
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


class TestLegacyRoundPlayPlan:
    def test_executor_plan_dict_is_unchanged(self):
        legacy = RealtimeSessionExecutor._round_play_plan({
            'timing': 'response',
            'is_reject': False,
        })

        assert legacy == {
            'timing': 'response',
            'play_during_reply': True,
            'wait_prev_reply': False,
            'expect_reply': True,
        }

    def test_reject_plan_dict_is_unchanged(self):
        legacy = RealtimeSessionExecutor._round_play_plan({
            'timing': 'silence',
            'is_reject': 'yes',
        })

        assert legacy == {
            'timing': 'silence',
            'play_during_reply': False,
            'wait_prev_reply': True,
            'expect_reply': False,
        }
