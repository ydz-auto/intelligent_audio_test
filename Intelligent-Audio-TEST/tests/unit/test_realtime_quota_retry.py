# -*- coding: utf-8 -*-
"""Realtime 建连配额退避单测：厂商并发配额不足时指数退避重试。

覆盖：
- _is_quota_exceeded 识别火山 45000292 / quota / concurrency 文案
- 配额错误重试后成功（退避间隔 5s、10s，失败 client 均被关闭）
- 非配额错误立即失败、不重试
- 重试耗尽后抛 ConnectionError
"""
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import api_test_service.core.realtime_session_executor as rt_mod
from api_test_service.core.realtime_session_executor import (
    RealtimeSessionExecutor,
    _is_quota_exceeded,
)

QUOTA_DETAIL = '45000292 quota exceeded for types: concurrency'


class _FakeClient:
    def __init__(self, ok, detail=None):
        self._ok = ok
        self.last_error = detail
        self.closed = False
        self.connect_called = False

    def connect(self):
        self.connect_called = True
        return True

    def pre_process(self, *args, **kwargs):
        return self._ok

    def close(self):
        self.closed = True


def _executor(clients):
    ex = RealtimeSessionExecutor.__new__(RealtimeSessionExecutor)
    ex._executor = SimpleNamespace(_log=lambda *a, **k: None)
    ex._cfg = lambda key, default: {
        'handshake_retry_max_attempts': 4,
        'handshake_retry_base_seconds': 5,
        'handshake_retry_max_seconds': 60,
    }.get(key, default)
    ex._resolve_realtime_transport = lambda *a, **k: clients.pop(0)
    return ex


_API = SimpleNamespace(id=7, proxy_type=None, proxy_url=None)


def _open(ex):
    return ex._open_session_with_quota_retry(
        1, 2, 'rt-1-7', {}, {}, _API, 'ws://mock', {}, 100, {}, {})


class TestIsQuotaExceeded:
    def test_vendor_quota_message(self):
        assert _is_quota_exceeded(QUOTA_DETAIL) is True

    def test_other_errors_not_retried(self):
        assert _is_quota_exceeded('invalid api key') is False
        assert _is_quota_exceeded(None) is False
        assert _is_quota_exceeded('') is False


class TestQuotaRetry:
    def test_retries_with_exponential_backoff_then_succeeds(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))
        bad1 = _FakeClient(False, QUOTA_DETAIL)
        bad2 = _FakeClient(False, QUOTA_DETAIL)
        good = _FakeClient(True)
        ex = _executor([bad1, bad2, good])

        client = _open(ex)

        assert client is good
        assert sleeps == [5, 10]
        assert bad1.closed and bad2.closed
        assert good.closed is False

    def test_non_quota_error_fails_without_retry(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))
        bad = _FakeClient(False, 'invalid api key')
        ex = _executor([bad])

        with pytest.raises(ConnectionError, match='invalid api key'):
            _open(ex)
        assert sleeps == []
        assert bad.closed is True

    def test_exhausted_attempts_raise(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))
        clients = [_FakeClient(False, QUOTA_DETAIL) for _ in range(4)]
        ex = _executor(clients)

        with pytest.raises(ConnectionError, match='session.updated'):
            _open(ex)
        assert sleeps == [5, 10, 20]
        assert all(c.closed for c in clients)
