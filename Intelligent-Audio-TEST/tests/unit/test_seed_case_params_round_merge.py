# -*- coding: utf-8 -*-
"""Seed 打断用例参数链路：_load_case_config 按轮合并 algorithm_params 进 rounds。

背景（与 e2e 豆包/小艺打断逻辑对齐）：打断用例包导入的轮次仅含
round_number+audios，打断语义参数（is_interruption / timing / ai_start_timeout）
全部落在用例 algorithm_params 独立列（按轮分组）。e2e 路径经
shared._db_mixin._validate_and_get_data 把列按轮合并进 config.rounds[]；
API 路径 _load_case_config 此前未合并 → 种子适配器 resolve_round_mode
读不到用例参数，打断轮被当正常轮执行（非 barge-in）。

覆盖：
- 合并口径与 e2e 一致：round_number 命中 → round_item['algorithm_params'] =
  [{field_code, field_value}] 列表形态（api_session_executor._build_round_context /
  grpc_stream_executor._round_context 既有消费形态）
- 无列 / 轮次无对应条目 → 不加键（零回归）
- 旧数据 rounds[0].algorithm_params dict 形态注入 case_config['algorithm_params']
  的既有行为保留；列与旧数据并存时列覆盖（e2e 同口径）
- 链路交叉验证：合并后的打断轮经 DoubaoSeedRealtimeAdapter.resolve_round_mode
  识别为打断轮（用例参数 is_interruption / timing 词表）
"""
import os
from unittest.mock import MagicMock

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

import api_test_service.core.api_executor as api_executor_module
from api_test_service.core.api_executor import APIExecutor
from shared.models.common_enums import RealtimeRoundMode


def _make_executor(monkeypatch, detail_payload):
    """跳过 __init__ 的 APIExecutor + 桩化 _testcase_acl 返回给定用例详情。"""
    executor = APIExecutor.__new__(APIExecutor)
    executor._log = MagicMock(name='_log')

    testcase_acl = MagicMock(name='testcase_acl')
    testcase_acl.get_test_case_detail.return_value = detail_payload
    monkeypatch.setattr(api_executor_module, '_testcase_acl', testcase_acl)
    return executor


def _interrupt_case_detail():
    """打断用例包导入形态：rounds 仅 round_number+audios，参数在独立列（按轮分组）"""
    return {
        'id': 101,
        'name': '打断用例',
        'config': {
            'rounds': [
                {'round_number': 1, 'audios': [{'audio_id': 1, 'spl': 65,
                                                'play_order': 1}]},
                {'round_number': 2, 'audios': [{'audio_id': 2, 'spl': 65,
                                                'play_order': 1}]},
            ],
        },
        'algorithm_params': [
            {'round_number': 1, 'params': [
                {'field_code': 'query', 'field_value': '讲个长故事'},
            ]},
            {'round_number': 2, 'params': [
                {'field_code': 'is_interruption', 'field_value': True},
                {'field_code': 'timing', 'field_value': 'response'},
                {'field_code': 'ai_start_timeout', 'field_value': 12},
            ]},
        ],
    }


class TestLoadCaseConfigRoundParamsMerge:
    def test_merge_per_round_params_by_round_number(self, monkeypatch):
        executor = _make_executor(monkeypatch, _interrupt_case_detail())
        case_config = executor._load_case_config(101)
        rounds = case_config['rounds']
        assert rounds[0]['algorithm_params'] == [
            {'field_code': 'query', 'field_value': '讲个长故事'}]
        assert rounds[1]['algorithm_params'] == [
            {'field_code': 'is_interruption', 'field_value': True},
            {'field_code': 'timing', 'field_value': 'response'},
            {'field_code': 'ai_start_timeout', 'field_value': 12}]

    def test_no_column_or_no_entry_keeps_round_untouched(self, monkeypatch):
        # 无 algorithm_params 列：不加键
        detail = {'config': {'rounds': [
            {'round_number': 1, 'audios': []}]}}
        executor = _make_executor(monkeypatch, detail)
        rounds = executor._load_case_config(1)['rounds']
        assert 'algorithm_params' not in rounds[0]

        # 列存在但轮次无对应条目：不加键
        detail2 = {'config': {'rounds': [
            {'round_number': 3, 'audios': []}]},
            'algorithm_params': [{'round_number': 1, 'params': [
                {'field_code': 'query', 'field_value': 'x'}]}]}
        executor2 = _make_executor(monkeypatch, detail2)
        rounds2 = executor2._load_case_config(1)['rounds']
        assert 'algorithm_params' not in rounds2[0]

    def test_legacy_dict_form_case_params_injection_preserved(self, monkeypatch):
        """旧数据：rounds[0].algorithm_params 为 dict → 注入 case_config 顶层（既有行为）"""
        detail = {'config': {'rounds': [
            {'round_number': 1, 'audios': [],
             'algorithm_params': {'query': '你好'}}]}}
        executor = _make_executor(monkeypatch, detail)
        case_config = executor._load_case_config(1)
        assert case_config['algorithm_params'] == {'query': '你好'}

    def test_column_overrides_legacy_round_dict_params(self, monkeypatch):
        """列与轮内旧 dict 并存：列覆盖（e2e _db_mixin 同口径），顶层注入跳过列表形态"""
        detail = _interrupt_case_detail()
        detail['config']['rounds'][0]['algorithm_params'] = {'query': '旧'}
        executor = _make_executor(monkeypatch, detail)
        case_config = executor._load_case_config(101)
        assert case_config['rounds'][0]['algorithm_params'] == [
            {'field_code': 'query', 'field_value': '讲个长故事'}]
        assert 'algorithm_params' not in case_config


class TestMergedRoundRecognizedBySeedAdapter:
    """链路交叉验证：合并后的打断轮 → 种子适配器识别为打断轮（e2e 同口径）"""

    def test_merged_interrupt_round_resolves_interruption(self, monkeypatch):
        from api_test_service.infrastructure.adapters.realtime.doubao_seed.v1 import (
            DoubaoSeedRealtimeAdapter,
        )
        executor = _make_executor(monkeypatch, _interrupt_case_detail())
        rounds = executor._load_case_config(101)['rounds']
        adapter = DoubaoSeedRealtimeAdapter(
            MagicMock(id=1, endpoint='ws://127.0.0.1:1', api_endpoints=[],
                      meta={}, max_timeout=30, vendor=None),
            case_config={})
        assert adapter.resolve_round_mode(rounds[0]) is RealtimeRoundMode.NORMAL
        assert adapter.resolve_round_mode(rounds[1]) is RealtimeRoundMode.INTERRUPTION

    def test_merged_timing_only_round_resolves_interruption(self, monkeypatch):
        """仅 timing 词表（无显式 is_interruption）的拒识打断型轮同样识别"""
        from api_test_service.infrastructure.adapters.realtime.doubao_seed.v1 import (
            DoubaoSeedRealtimeAdapter,
        )
        detail = _interrupt_case_detail()
        detail['algorithm_params'][1] = {'round_number': 2, 'params': [
            {'field_code': 'timing', 'field_value': '回复过程中'}]}
        executor = _make_executor(monkeypatch, detail)
        rounds = executor._load_case_config(101)['rounds']
        adapter = DoubaoSeedRealtimeAdapter(
            MagicMock(id=1, endpoint='ws://127.0.0.1:1', api_endpoints=[],
                      meta={}, max_timeout=30, vendor=None),
            case_config={})
        assert adapter.resolve_round_mode(rounds[1]) is RealtimeRoundMode.INTERRUPTION
