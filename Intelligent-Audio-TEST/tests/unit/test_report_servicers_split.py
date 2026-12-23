# -*- coding: utf-8 -*-
"""report_service gRPC servicers 拆分回归锁：re-export 兼容 + 响应构造。"""
import json
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from report_service.interfaces.grpc import servicers
from report_service.interfaces.grpc.servicers import benchmark, studio


def test_servicers_reexport_split_classes():
    assert servicers.BenchmarkServicer is benchmark.BenchmarkServicer
    assert servicers.StudioServicer is studio.StudioServicer
    assert issubclass(servicers.ReportServicer, object)
    assert servicers.ReportServicer is not servicers.BenchmarkServicer


def test_benchmark_servicer_resp_serializes_data():
    resp = benchmark.BenchmarkServicer._resp(
        True, 'ok', {'rank': 1}, code=201)
    assert resp.success is True
    assert resp.message == 'ok'
    assert resp.code == 201
    assert json.loads(resp.data) == {'rank': 1}
    empty = benchmark.BenchmarkServicer._resp(False)
    assert empty.success is False
    assert empty.data == ''


def test_studio_servicer_resp_serializes_data():
    resp = studio.StudioServicer._resp(
        True, 'saved', {'document_id': 'd1'}, code=200)
    assert resp.success is True
    assert resp.code == 200
    assert json.loads(resp.data) == {'document_id': 'd1'}
    assert studio.StudioServicer._resp(True).data == ''
