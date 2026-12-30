# -*- coding: utf-8 -*-
"""报告参考参数构建降级回归（生产缺陷：algorithm_service 不可达阻塞报告构建）。

覆盖：
- 无 adjusted refs / reference_params 为空 / config 不含参考参数路径 → 不调 gRPC，直接 {};
- algorithm_service 不可达（调用抛错）→ 降级为空并记日志，不阻塞报告构建；
- 有参考参数（独立列 / config rounds 路径 / result_data 对齐参考）→ 仍走远端并返回;
- ACL 仓储层：空入参不调远端、远端失败有限重试后降级 None 不抛 RuntimeError。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import logging

import pytest

import report_service.application.services.report_data_builder_case_mixin as mixin
import report_service.infrastructure.acl.algorithm_acl_repository as acl_mod
import shared.clients.grpc_clients as shared_grpc_clients
from report_service.application.services.report_data_builder_case_mixin import (
    ReportDataCaseMixin,
)
from report_service.infrastructure.acl.algorithm_acl_repository import (
    AlgorithmConfigAclRepositoryImpl,
)


def _result_with_refs(refs, *, result_id=101, device_id=7):
    return {
        'id': result_id,
        'device_id': device_id,
        'result_type': 'default',
        'result_data': {'adjusted_reference_params': refs},
        'result_data_path': None,
    }


class TestGetReferenceParams:
    def test_no_reference_params_does_not_call_grpc(self, monkeypatch):
        calls = []

        def _fake(payload):
            calls.append(payload)
            raise AssertionError('无参考参数不应调用 algorithm_service')

        monkeypatch.setattr(
            mixin, '_grpc_algo_get_reference_params_for_report', _fake)

        assert ReportDataCaseMixin._get_reference_params(
            {'config': {}}, []) == {}
        # config 有结构但没有任何参考参数路径，同样不调远端
        assert ReportDataCaseMixin._get_reference_params(
            {'config': {'rounds': [{'roundNumber': 1, 'audios': []}]}}, []) == {}
        assert ReportDataCaseMixin._get_reference_params(
            {'reference_params': []}, []) == {}
        assert ReportDataCaseMixin._get_reference_params(
            {'reference_params': None}, []) == {}
        assert calls == []

    def test_algorithm_unreachable_degrades_without_blocking(self, monkeypatch,
                                                             caplog):
        def _boom(payload):
            raise RuntimeError('algorithm_service unavailable')

        monkeypatch.setattr(
            mixin, '_grpc_algo_get_reference_params_for_report', _boom)
        case = {'reference_params': [
            {'round_number': 1, 'reference_params_path': 'oss://ref/1.json'},
        ]}
        with caplog.at_level(logging.WARNING,
                             logger=mixin.logger.name):
            result = ReportDataCaseMixin._get_reference_params(case, [])
        assert result == {}
        assert '降级为空' in caplog.text

        # adjusted refs 路径远端不可达同样降级
        results = [_result_with_refs([{'code': 'ref_text', 'value': 'x'}])]
        with caplog.at_level(logging.WARNING,
                             logger=mixin.logger.name):
            assert ReportDataCaseMixin._get_reference_params({}, results) == {}

    def test_reference_params_present_calls_grpc(self, monkeypatch):
        seen = []
        expected = {'ref_text': {'code': 'ref_text', 'type': 'text',
                                 'value': '标准文本'}}

        def _fake(payload):
            seen.append(payload)
            return expected

        monkeypatch.setattr(
            mixin, '_grpc_algo_get_reference_params_for_report', _fake)
        ref_col = [{'round_number': 1,
                    'reference_params_path': 'oss://ref/1.json'}]
        case = {'reference_params': ref_col}
        assert ReportDataCaseMixin._get_reference_params(case, []) == expected
        assert seen == [ref_col]
        # 已展开的参考参数字典（非路径形态）同样视为有参考参数
        flat_ref = {'ref_text': {'code': 'ref_text', 'type': 'text',
                                 'value': '标准文本'}}
        assert ReportDataCaseMixin._get_reference_params(
            {'reference_params': flat_ref}, []) == expected
        assert seen[-1] == flat_ref

    def test_config_rounds_reference_path_calls_grpc(self, monkeypatch):
        seen = []
        expected = {'ref_text': {'code': 'ref_text', 'value': 'Y'}}

        def _fake(payload):
            seen.append(payload)
            return expected

        monkeypatch.setattr(
            mixin, '_grpc_algo_get_reference_params_for_report', _fake)
        config = {'rounds': [
            {'roundNumber': 1, 'referenceParamsPath': 'oss://ref/r1.json'},
        ]}
        assert ReportDataCaseMixin._get_reference_params(
            {'config': config}, []) == expected
        assert seen == [config]

    def test_adjusted_reference_params_present_calls_grpc(self, monkeypatch):
        seen = []
        refs = [{'code': 'ref_text', 'value': 'X'}]
        expected = {'ref_text': {'code': 'ref_text', 'value': 'X'}}

        def _fake(payload):
            seen.append(payload)
            return expected

        monkeypatch.setattr(
            mixin, '_grpc_algo_get_reference_params_for_report', _fake)
        results = [_result_with_refs(refs)]
        assert ReportDataCaseMixin._get_reference_params({}, results) == expected
        assert seen == [{'reference_params': refs}]


class TestAlgorithmAclReferenceParamsDegrade:
    def test_empty_input_does_not_call_remote(self, monkeypatch):
        def _boom(payload):
            raise AssertionError('空参考参数不应触达 algorithm_service')

        monkeypatch.setattr(
            shared_grpc_clients, 'algo_get_reference_params_for_report', _boom)
        impl = AlgorithmConfigAclRepositoryImpl()
        assert impl.get_reference_params_for_report(None) is None
        assert impl.get_reference_params_for_report({}) is None
        assert impl.get_reference_params_for_report(
            {'rounds': [{'roundNumber': 1, 'audios': []}]}) is None

    def test_remote_unreachable_returns_none_no_raise(self, monkeypatch,
                                                      caplog):
        def _down(payload):
            return None  # shared 客户端在连接失败/超时后返回 None

        monkeypatch.setattr(
            shared_grpc_clients, 'algo_get_reference_params_for_report', _down)
        monkeypatch.setattr(acl_mod, '_REFERENCE_PARAMS_RETRY_INTERVAL_SECONDS', 0)
        impl = AlgorithmConfigAclRepositoryImpl()
        with caplog.at_level(logging.ERROR, logger=acl_mod.logger.name):
            dto = impl.get_reference_params_for_report(
                {'reference_params': [{'code': 'ref_text', 'value': 'X'}]})
        assert dto is None
        assert '降级为空' in caplog.text

    def test_remote_exception_returns_none_no_raise(self, monkeypatch):
        def _raise(payload):
            raise ConnectionError('algorithm_service refused')

        monkeypatch.setattr(
            shared_grpc_clients, 'algo_get_reference_params_for_report', _raise)
        monkeypatch.setattr(acl_mod, '_REFERENCE_PARAMS_RETRY_INTERVAL_SECONDS', 0)
        impl = AlgorithmConfigAclRepositoryImpl()
        assert impl.get_reference_params_for_report(
            [{'code': 'ref_text', 'value': 'X'}]) is None

    def test_success_payload_roundtrip(self, monkeypatch):
        payload = {'ref_text': {'code': 'ref_text', 'type': 'text',
                                'value': '标准文本'}}
        seen = []

        def _ok(col):
            seen.append(col)
            return payload

        monkeypatch.setattr(
            shared_grpc_clients, 'algo_get_reference_params_for_report', _ok)
        col = {'reference_params': [{'code': 'ref_text', 'value': '标准文本'}]}
        dto = AlgorithmConfigAclRepositoryImpl().get_reference_params_for_report(col)
        assert dto is not None
        assert dto.result_data == payload
        assert seen == [col]
