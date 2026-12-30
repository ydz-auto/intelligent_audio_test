# -*- coding: utf-8 -*-
"""INT-116 测试工程师独立验收补充：DB 会话作用域收窄 + 终态写库入口接线守卫。

开发侧 tests/unit/evaluation/test_int116_evaluation_terminal_state.py 已覆盖：
清理器不重建 engine、仓储内联重试、延迟队列补写/去重/超窗、
mark_case_failed_if_active 兜底。本文件补齐其余两个守卫面
（修复①的编排层与修复②的 INT-107 终态入口）：

A. 会话收窄（连接池耗尽修复的编排层守卫）：
   1. process_group_dimension_results —— gRPC 读取 TestResult 发生在
      get_db_session() 之前；_build_and_store_algorithm_results（多次
      gRPC+文件 IO）与 TaskCase 状态推进发生在会话 close 之后；
      open→close 窗口内禁止任何跨服务调用（事故形态：持连接做 30s 级
      gRPC，pool 3+5 被同步占满）。
   2. aggregate_round_results —— aggregated 的 gRPC 写回在会话释放后执行。
   3. update_all_dimensions_in_group_failed —— 本地 commit 失败（连接池
      耗尽场景）不得阻断 TaskCase failed 终态推进；gRPC 在会话释放后。
B. 接线（INT-107 终态口径入口）：
   4. update_task_case_status_in_db —— 持续失败返回 0 且转延迟队列
      （evaluation_status/error_message 随行）；成功返回 1 且不入队。
   5. update_task_status_with_retry —— 任务级终态失败同样转延迟队列。
"""
import os
import tempfile
from types import SimpleNamespace

os.environ.setdefault('DATABASE_URL',
                      'sqlite:///' + tempfile.mkdtemp(prefix='int116_t_') + '/guard.db')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from evaluation_service.infrastructure.acl import task_acl_repository
import evaluation_service.infrastructure.acl.task_case_status_retry as retry_mod
from evaluation_service.infrastructure.acl.task_case_status_retry import (
    TaskStatusRetryQueue,
)
from evaluation_service.infrastructure import evaluation_mixin as em
from evaluation_service.infrastructure.persistence import _result_group_mixin as group_mod
from evaluation_service.infrastructure.persistence import _result_dimension_mixin as dim_mod
from evaluation_service.infrastructure.persistence import round_aggregator as agg_mod
from evaluation_service.infrastructure.persistence._result_group_mixin import GroupResultMixin
from evaluation_service.infrastructure.persistence._result_dimension_mixin import DimensionResultMixin
from evaluation_service.infrastructure.persistence.round_aggregator import RoundAggregator


# ==================== 测试夹具 ====================

class _EventLog(list):
    def add(self, label):
        self.append(label)


class _FakeQuery:
    def filter(self, *a, **k):
        return self

    def all(self):
        return []

    def first(self):
        return None


class _FakeSession:
    """只记录生命周期事件的假会话，供窗口断言使用。"""

    def __init__(self, events, commit_error=None, trd=None):
        self._events = events
        self._commit_error = commit_error
        self._trd = trd

    def query(self, *a, **k):
        return _FakeQuery()

    def get(self, *a, **k):
        return self._trd

    def add(self, *a, **k):
        pass

    def commit(self):
        if self._commit_error is not None:
            raise self._commit_error
        self._events.add('session_commit')

    def rollback(self):
        self._events.add('session_rollback')

    def close(self):
        self._events.add('session_close')


class _TestResultDTO:
    def __init__(self):
        self.api_id = 77
        self.device_id = 'dev-1'
        self.test_case_id = 'C-9'


def _bare(mixin_cls):
    return object.__new__(mixin_cls)


def _patch_session_factory(monkeypatch, module, events, commit_error=None, trd=None):
    def _factory():
        events.add('session_open')
        return _FakeSession(events, commit_error=commit_error, trd=trd)
    monkeypatch.setattr(module, 'get_db_session', _factory)


def _assert_no_cross_service_in_session_window(events):
    window = _window_between(events, 'session_open', 'session_close')
    leaked = [e for e in window if e.startswith('grpc') or e.startswith('build_and_store')]
    assert not leaked, f'持连接窗口内出现跨服务调用/长IO: {leaked}'


def _window_between(events, start, end):
    return events[events.index(start) + 1:events.index(end)]


@pytest.fixture()
def silent_queue(monkeypatch):
    """独立队列实例：关掉后台线程，只检查入队内容。"""
    monkeypatch.setattr(TaskStatusRetryQueue, '_ensure_worker_locked',
                        lambda self: None)
    queue = TaskStatusRetryQueue()
    monkeypatch.setattr(retry_mod, 'task_status_retry_queue', queue)
    return queue


def _patch_inline_sleep(monkeypatch):
    # 内联重试退避 0.5s/1.0s 在单测里跳过；monkeypatch 会自动还原全局 time.sleep
    monkeypatch.setattr(retry_mod.time, 'sleep', lambda s: None)


# ==================== A1. process_group_dimension_results 会话收窄 ====================

def test_group_dimension_results_no_cross_service_in_session_window(monkeypatch):
    events = _EventLog()
    _patch_session_factory(monkeypatch, group_mod, events)
    _patch_memory_payload_store(monkeypatch)
    monkeypatch.setattr(
        task_acl_repository, 'get_test_result_by_id',
        lambda result_id: (events.add('grpc_get_test_result'), _TestResultDTO())[1])

    obj = _bare(GroupResultMixin)
    obj.parse_dimension_result = lambda resp, dim: ('raw', 3.5)
    obj._log = lambda *a, **k: None
    obj.update_dimension_result_completed = lambda *a, **k: events.add('dim_update')
    obj._build_and_store_algorithm_results = \
        lambda *a, **k: events.add('build_and_store_grpc_io')
    obj.check_all_dimensions_completed = \
        lambda *a, **k: (events.add('grpc_check_completed'), True)[1]
    obj.is_multi_round_result = lambda *a, **k: False
    obj.update_task_case_status = \
        lambda *a, **k: events.add('grpc_case_status_update')

    obj.process_group_dimension_results(
        resp_data={'name': 'x'}, group_items=[({'id': 1, 'name': 'a'}, 11)],
        task_id=9, test_case_id='C-9', result_id=5, api_request_body={},
        device_type='http_api')

    assert events == [
        'grpc_get_test_result',   # 会话外
        'session_open', 'dim_update', 'session_commit', 'session_close',
        'build_and_store_grpc_io',   # 会话外
        'grpc_check_completed',      # 会话外
        'grpc_case_status_update',   # 会话外
    ]
    _assert_no_cross_service_in_session_window(events)


# ==================== A2. aggregate_round_results gRPC 写回移出会话 ====================

def test_aggregate_round_results_grpc_writeback_after_session_close(monkeypatch):
    events = _EventLog()
    _patch_session_factory(monkeypatch, agg_mod, events)

    obj = _bare(RoundAggregator)
    obj._log = lambda *a, **k: None
    obj._update_algorithm_result_aggregated = \
        lambda *a, **k: events.add('grpc_writeback_aggregated')

    result = obj.aggregate_round_results(result_id=5, task_id=9, test_case_id='C-9')

    assert result == {'round_count': 0, 'completed_rounds': 0}
    assert events == ['session_open', 'session_commit', 'session_close',
                      'grpc_writeback_aggregated']
    _assert_no_cross_service_in_session_window(events)


# ==================== A3. update_all_dimensions_in_group_failed 容错与收窄 ====================

def _patch_memory_payload_store(monkeypatch):
    """INT-1809（C2）：原始报文走对象外置，单测注入内存存储（不碰 OSS）。

    组处理与维度写入两个模块各自持有该单例引用，一并替换。
    """
    from shared.infrastructure.raw_payload_store import RawPayloadStore

    objects = {}

    def _upload(data, key):
        objects[key] = data
        return f'oss://case_result/{key}'

    def _download(uri):
        return objects[uri.split('case_result/', 1)[1]]

    store = RawPayloadStore(uploader=_upload, downloader=_download)
    monkeypatch.setattr(dim_mod, 'raw_payload_store', store)
    monkeypatch.setattr(group_mod, 'raw_payload_store', store)

def test_group_case_failed_not_blocked_by_local_commit_failure(monkeypatch):
    """本地 TRD 落库失败（连接池耗尽）不得跳过 TaskCase 终态推进。

    事故形态：原实现 commit 抛异常直接冒泡，TaskCase 终态推进被跳过，
    用例永久停留 evaluating。
    INT-174 口径更新：组失败不再无条件把 TaskCase 置 failed，改为交给
    update_task_case_status 统一收尾（检查所有维度到终态后判定）；守卫点
    不变——统一收尾仍须在会话释放后执行，且不被本地 commit 失败阻断。
    INT-174 缺陷3：本地写库带 3 次有界重试，重试耗尽后经 gRPC 侧兜底
    （mark_case_failed_if_active）落用例 failed 终态，保证可达终态。
    """
    events = _EventLog()
    _patch_session_factory(monkeypatch, dim_mod, events,
                           commit_error=RuntimeError('QueuePool exhausted'),
                           trd=SimpleNamespace(test_result_id=77))
    # 重试退避在单测里跳过
    monkeypatch.setattr(dim_mod.time, 'sleep', lambda s: None)
    _patch_memory_payload_store(monkeypatch)

    obj = _bare(DimensionResultMixin)
    obj._log = lambda *a, **k: None
    obj.update_dimension_result_failed = lambda *a, **k: events.add('trd_fail_write')
    obj.update_task_case_status = lambda *a, **k: events.add('grpc_case_failed')
    obj.mark_case_failed_if_active = lambda *a, **k: events.add('grpc_fallback_case_failed')

    obj.update_all_dimensions_in_group_failed(
        group_items=[({'id': 1, 'name': 'a'}, 11)],
        error_message='endpoint unreachable', task_id=9, test_case_id='C-9',
        api_raw_response={}, api_request_body={})

    assert 'grpc_case_failed' in events
    # 重试耗尽（3 次写尝试）后 gRPC 兜底收口
    assert events.count('trd_fail_write') == 3
    assert events.index('grpc_fallback_case_failed') < events.index('grpc_case_failed')
    assert events.index('session_close') < events.index('grpc_case_failed')


def test_group_failed_local_write_retry_then_success_no_fallback(monkeypatch):
    """本地写库首次失败、重试成功：不触发 gRPC 兜底（常规路径语义不变）。"""
    events = _EventLog()
    attempts = {'n': 0}

    class _FlakySession(_FakeSession):
        def commit(self):
            attempts['n'] += 1
            if attempts['n'] == 1:
                raise RuntimeError('QueuePool exhausted')
            self._events.add('session_commit')

    def _factory():
        events.add('session_open')
        return _FlakySession(events, trd=SimpleNamespace(test_result_id=77))

    monkeypatch.setattr(dim_mod, 'get_db_session', _factory)
    monkeypatch.setattr(dim_mod.time, 'sleep', lambda s: None)

    obj = _bare(DimensionResultMixin)
    obj._log = lambda *a, **k: None
    obj.update_dimension_result_failed = lambda *a, **k: events.add('trd_fail_write')
    obj.update_task_case_status = lambda *a, **k: events.add('grpc_case_failed')
    obj.mark_case_failed_if_active = lambda *a, **k: events.add('grpc_fallback_case_failed')

    obj.update_all_dimensions_in_group_failed(
        group_items=[({'id': 1, 'name': 'a'}, 11)],
        error_message='endpoint unreachable', task_id=9, test_case_id='C-9')

    assert events.count('trd_fail_write') == 2
    assert 'grpc_fallback_case_failed' not in events
    assert 'grpc_case_failed' in events


def test_group_case_failed_after_clean_commit(monkeypatch):
    """干净提交后同样走统一收尾：TRD 失败标记先落库（供统一收尾读取），
    会话释放后推进 TaskCase 终态（INT-174：update_task_case_status 统一判定）。"""
    events = _EventLog()
    _patch_session_factory(monkeypatch, dim_mod, events,
                           trd=SimpleNamespace(test_result_id=77))

    obj = _bare(DimensionResultMixin)
    obj._log = lambda *a, **k: None
    obj.update_dimension_result_failed = lambda *a, **k: events.add('trd_fail_write')
    obj.update_task_case_status = lambda *a, **k: events.add('grpc_case_failed')

    obj.update_all_dimensions_in_group_failed(
        group_items=[({'id': 1, 'name': 'a'}, 11)],
        error_message='endpoint unreachable', task_id=9, test_case_id='C-9')

    assert events == ['session_open', 'trd_fail_write', 'session_commit',
                      'session_close',
                      # 统一收尾：读取首个 TRD 定位 result_id（第二次短会话），
                      # 随后在会话外推进 TaskCase 终态
                      'session_open', 'session_close', 'grpc_case_failed']


# ==================== B4. update_task_case_status_in_db 终态入口接线 ====================

def test_update_task_case_status_in_db_persistent_failure_enqueues(silent_queue, monkeypatch):
    """INT-107 终态写入口：内联重试耗尽 → 返回 0 且转延迟队列补写。"""
    _patch_inline_sleep(monkeypatch)
    calls = {'n': 0}

    def _update(**kwargs):
        calls['n'] += 1
        raise RuntimeError('task_service down')

    # 说明：此处 stub 直接替换仓储方法，异常一次即冒泡（仓储内的 3 次内联
    # 重试已由开发侧 test_repo_update_task_case_status_persistent_failure
    # 以 gRPC stub 层覆盖）；本测试守卫的是"仍失败 → 转延迟队列"的接线。
    monkeypatch.setattr(task_acl_repository, 'update_task_case_status', _update)

    ret = em.update_task_case_status_in_db(
        None, task_id=9, test_case_id='C-9', status='failed',
        evaluation_status='failed', error_message='endpoint unreachable')

    assert ret == 0
    assert calls['n'] == 1
    key = (9, 'C-9')
    assert key in silent_queue._pending_case
    item = silent_queue._pending_case[key]
    # INT-2234：评估侧只回写评估终态，不写复合 status（执行状态不回写）——
    # 补写时由 task_service 按行自身 execution + evaluation 派生，仍可收敛
    assert item.status == ''
    assert item.evaluation_status == 'failed'
    assert item.error_message == 'endpoint unreachable'


def test_update_task_case_status_in_db_success_no_enqueue(silent_queue, monkeypatch):
    calls = {'n': 0}

    def _update(**kwargs):
        calls['n'] += 1
        return True

    monkeypatch.setattr(task_acl_repository, 'update_task_case_status', _update)

    ret = em.update_task_case_status_in_db(
        None, task_id=9, test_case_id='C-9', status='completed',
        evaluation_status='completed')

    assert ret == 1
    assert calls['n'] == 1
    assert not silent_queue._pending_case


# ==================== B5. 任务级终态包装接线 ====================

def test_update_task_status_with_retry_failure_enqueues(silent_queue, monkeypatch):
    _patch_inline_sleep(monkeypatch)
    monkeypatch.setattr(task_acl_repository, 'update_task_status',
                        lambda *a, **k: False)

    ok = em.update_task_status_with_retry(9, 'failed')

    assert ok is False
    assert 9 in silent_queue._pending_task
    assert silent_queue._pending_task[9].status == 'failed'


def test_update_task_status_with_retry_success_no_enqueue(silent_queue, monkeypatch):
    monkeypatch.setattr(task_acl_repository, 'update_task_status',
                        lambda *a, **k: True)

    ok = em.update_task_status_with_retry(9, 'completed')

    assert ok is True
    assert not silent_queue._pending_task
