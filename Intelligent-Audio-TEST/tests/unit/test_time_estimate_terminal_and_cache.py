# -*- coding: utf-8 -*-
"""时间预估读路径收敛：终态跳过重算 + 运行中 TTL 缓存 + 不再往任务日志流写 DEBUG。

原缺陷：任务详情/进度推送每次调用 `calculate_time_estimate` 都会重跑「历史任务画像 +
用例时长 + 音频时长」全量查询，并往任务日志流写「开始计算任务 N 的时间预估」「总用例数=N」
两条 DEBUG。终态任务（completed/failed/stopped）的时长早已定格，用户复看详情、前端轮询
刷新都会再算一遍，任务日志面板呈现为持续刷屏。
"""
import os
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

# BaseConfig 在 import 时校验环境变量（本用例纯单测不触库，与仓库既有测试同款兜底）
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from shared.utils.event_manager import _time_estimate as time_estimate_mod
from shared.utils.event_manager import EventManager


@pytest.fixture(autouse=True)
def _clear_cache():
    time_estimate_mod._time_estimate_cache.clear()
    yield
    time_estimate_mod._time_estimate_cache.clear()


def _make_event_manager():
    """EventManager 实例：任务日志收集到内存，便于断言「不写任务日志流」。"""
    em = EventManager(None)
    em.logs = []
    em._log = lambda level, content, task_id=None, **kwargs: em.logs.append((level, content))
    return em


def _task(status, started_at=None, completed_at=None, actual_duration=None, task_id=526):
    return SimpleNamespace(
        id=task_id,
        status=status,
        total_cases=2,
        completed_cases=1,
        failed_cases=0,
        started_at=started_at,
        completed_at=completed_at,
        updated_at=completed_at or started_at,
        actual_duration=actual_duration,
    )


@pytest.mark.parametrize('status', ['completed', 'failed', 'stopped'])
def test_terminal_task_uses_actual_duration_without_db_or_task_log(status, monkeypatch):
    """终态任务：按实际执行时长返回，不查库、不写任务日志流。"""
    started_at = datetime(2026, 12, 11, 10, 0, 0)
    completed_at = started_at + timedelta(seconds=120)

    def _fail_session():
        raise AssertionError('终态任务不应再创建 DB Session 重算预估')

    monkeypatch.setattr(time_estimate_mod, 'create_db_session', _fail_session)
    em = _make_event_manager()

    result = em.calculate_time_estimate(
        _task(status, started_at=started_at, completed_at=completed_at, actual_duration=120)
    )

    assert result['expected_total_time'] == 120
    # completed_at 是库内 UTC naive，展示串按东八区墙钟输出（+8）
    assert result['expected_complete_time'] == '2026-12-11 18:02:00'
    assert em.logs == []


def test_terminal_task_without_completed_at_falls_back_to_actual_duration(monkeypatch):
    """终态但缺 completed_at（如被停止）：回落 actual_duration，不重算预估。"""
    monkeypatch.setattr(
        time_estimate_mod, 'create_db_session',
        lambda: pytest.fail('终态任务不应创建 DB Session'),
    )
    em = _make_event_manager()

    result = em.calculate_time_estimate(
        _task('stopped', started_at=datetime(2026, 12, 11, 10, 0, 0), actual_duration=45)
    )

    assert result['expected_total_time'] == 45


def test_running_task_reuses_cached_estimate_within_ttl(monkeypatch):
    """运行中任务：TTL 内命中缓存，不再重复全量查询、不再写任务日志流。"""
    monkeypatch.setattr(
        time_estimate_mod, 'create_db_session',
        lambda: pytest.fail('TTL 内应命中缓存，不应创建 DB Session'),
    )
    time_estimate_mod._time_estimate_cache[526] = (time.time(), 300)
    em = _make_event_manager()

    result = em.calculate_time_estimate(
        _task('running', started_at=datetime(2026, 12, 11, 10, 0, 0))
    )

    assert result['expected_total_time'] == 300
    assert result['expected_complete_time']
    assert em.logs == []


def test_running_task_recomputes_after_cache_expired(monkeypatch):
    """运行中任务：缓存过期后重新计算（异常兜底返回默认 60 秒）。"""
    calls = []

    def _session():
        calls.append(True)
        raise RuntimeError('模拟查询失败')

    monkeypatch.setattr(time_estimate_mod, 'create_db_session', _session)
    expired_at = time.time() - time_estimate_mod.TIME_ESTIMATE_CACHE_TTL_SECONDS - 1
    time_estimate_mod._time_estimate_cache[526] = (expired_at, 300)

    result = _make_event_manager().calculate_time_estimate(
        _task('running', started_at=datetime(2026, 12, 11, 10, 0, 0))
    )

    assert calls, '缓存过期后应重新进入计算流程'
    assert result['expected_total_time'] == 60


def test_cache_prunes_expired_entries_when_over_capacity(monkeypatch):
    """缓存条目达到上限时清理过期项，避免长跑进程无界增长。"""
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_CACHE_MAX_ENTRIES', 2)
    expired_at = time.time() - time_estimate_mod.TIME_ESTIMATE_CACHE_TTL_SECONDS - 1
    time_estimate_mod._time_estimate_cache[1] = (expired_at, 10)
    time_estimate_mod._time_estimate_cache[2] = (time.time(), 20)

    time_estimate_mod._cache_put_expected_total(3, 30)

    assert set(time_estimate_mod._time_estimate_cache) == {2, 3}


# ────────────────────────── 预估模型：历史基准归一 / 系数配置化 ──────────────────────────

class _StubQuery:
    def __init__(self, session):
        self._session = session

    def filter(self, *args, **kwargs):
        return self

    def filter_by(self, **kwargs):
        return self

    def order_by(self, *args):
        return self

    def limit(self, *_args):
        return self

    def correlate(self, *_args):
        return self

    def first(self):
        return self._session.first_row

    def all(self):
        return self._session.rows


class _StubSession:
    """只回放固定聚合行的 Session 桩（不建表、不连库）。"""

    def __init__(self, rows=None, first_row=None):
        self.rows = rows or []
        self.first_row = first_row

    def query(self, *_columns):
        return _StubQuery(self)


def _hist_row(task_id, actual_duration, total_cases):
    return SimpleNamespace(id=task_id, actual_duration=actual_duration, total_cases=total_cases)


def test_historical_baseline_uses_task_level_duration(monkeypatch):
    """历史基准取任务级 actual_duration / total_cases（TaskCase.duration 成功路径恒为 0）。"""
    from task_service.infrastructure.persistence.models import Task as TaskModel, TaskCase

    monkeypatch.setattr(time_estimate_mod, '_session_query_exists', lambda *a, **k: True)
    session = _StubSession(rows=[
        _hist_row(1, 300, 10),
        _hist_row(2, 300, 10),
    ])

    per_case = time_estimate_mod._historical_seconds_per_case(
        session, _task('running', task_id=526), TaskCase, TaskModel, ('http_api',))

    assert per_case == 30.0


def test_historical_baseline_returns_none_when_sample_too_small(monkeypatch):
    """样本用例数不足下限时回退公式（返回 None）。"""
    from task_service.infrastructure.persistence.models import Task as TaskModel, TaskCase

    monkeypatch.setattr(time_estimate_mod, '_session_query_exists', lambda *a, **k: True)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_MIN_SAMPLE_CASES', 5)
    session = _StubSession(rows=[_hist_row(1, 300, 2)])

    assert time_estimate_mod._historical_seconds_per_case(
        session, _task('running', task_id=526), TaskCase, TaskModel, ('http_api',)) is None


def test_estimate_prefers_historical_baseline(monkeypatch):
    """有历史样本时直接用基准 × 用例数，不再走公式/音频查询。"""
    from shared.utils.event_manager._time_estimate import TimeEstimateMixin

    monkeypatch.setattr(TimeEstimateMixin, '_resolve_total_cases', staticmethod(lambda _tid: 10))
    monkeypatch.setattr(time_estimate_mod, '_historical_seconds_per_case',
                        lambda *a, **k: 30.0)
    monkeypatch.setattr(time_estimate_mod, '_sum_audio_seconds',
                        lambda *a, **k: pytest.fail('有历史基准时不应再查音频时长'))
    monkeypatch.setattr(time_estimate_mod, '_count_task_apis',
                        lambda *a, **k: pytest.fail('有历史基准时不应再查 API/设备数'))

    # first_row=None → 无物理用例（API 任务）
    estimated = TimeEstimateMixin()._estimate_total_seconds(_StubSession(), _task('running'))

    assert estimated == 300.0


def test_estimate_falls_back_to_configurable_formula(monkeypatch):
    """无历史样本时走公式，系数全部来自模块常量（可被环境变量覆盖）。"""
    from shared.utils.event_manager._time_estimate import TimeEstimateMixin

    monkeypatch.setattr(TimeEstimateMixin, '_resolve_total_cases', staticmethod(lambda _tid: 10))
    monkeypatch.setattr(time_estimate_mod, '_historical_seconds_per_case', lambda *a, **k: None)
    monkeypatch.setattr(time_estimate_mod, '_sum_audio_seconds', lambda *a, **k: 50.0)
    monkeypatch.setattr(time_estimate_mod, '_count_task_apis', lambda *_a, **_k: 2)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_HEALTH_CHECK_SECONDS', 4.0)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_TASK_CREATE_SECONDS', 2.0)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_STATUS_POLL_SECONDS', 1.0)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_STATUS_POLLS_PER_TASK', 2)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_RESULT_FETCH_SECONDS', 3.0)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_API_TASK_CLEANUP_SECONDS', 3.0)

    estimated = TimeEstimateMixin()._estimate_total_seconds(_StubSession(), _task('running'))

    # 健康检查 4×2 + (建单2 + 轮询1×2 + 取结果3 + 清理3)×(10×2) + 音频 50
    assert estimated == 4 * 2 + 10 * 10 * 2 + 50


def test_estimate_clamps_to_min_seconds_per_case(monkeypatch):
    """历史基准过小时夹到每用例下限，避免预计完成时间落在「现在」。"""
    from shared.utils.event_manager._time_estimate import TimeEstimateMixin

    monkeypatch.setattr(TimeEstimateMixin, '_resolve_total_cases', staticmethod(lambda _tid: 10))
    monkeypatch.setattr(time_estimate_mod, '_historical_seconds_per_case', lambda *a, **k: 1.0)
    monkeypatch.setattr(time_estimate_mod, 'TIME_ESTIMATE_MIN_SECONDS_PER_CASE', 2.0)

    estimated = TimeEstimateMixin()._estimate_total_seconds(_StubSession(), _task('running'))

    assert estimated == 20.0
