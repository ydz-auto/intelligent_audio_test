# -*- coding: utf-8 -*-
"""Perf：网关权限实时化缓存并发未命中收敛（single-flight）单测。

TTL 到期瞬间并发请求只允许一个 GetUserPermissions RPC，其余等待后命中缓存。
"""
import os
import threading
import time

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

import api_gateway.infrastructure.permission_cache as pc
from api_gateway.config.config import Config


@pytest.fixture(autouse=True)
def _clean_cache():
    with pc._lock:
        pc._cache.clear()
        pc._user_locks.clear()
    yield
    with pc._lock:
        pc._cache.clear()
        pc._user_locks.clear()


def test_concurrent_miss_single_rpc(monkeypatch):
    monkeypatch.setattr(Config, 'AUTH_PERMISSION_CACHE_TTL_SECONDS', 10)
    calls = []

    def _fetch(user_id):
        calls.append(user_id)
        time.sleep(0.15)
        return ['task:read', 'report:read']

    monkeypatch.setattr(pc, '_fetch_permissions', _fetch)

    results = []
    barrier = threading.Barrier(8)

    def _worker():
        barrier.wait()
        results.append(pc.resolve_permissions(7, ['fallback']))

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)

    assert len(calls) == 1
    assert len(results) == 8
    assert all(r == ['task:read', 'report:read'] for r in results)
    # TTL 内后续请求继续命中缓存
    assert pc.resolve_permissions(7, ['fallback']) == ['task:read', 'report:read']
    assert len(calls) == 1


def test_failure_falls_back_and_is_not_cached(monkeypatch):
    monkeypatch.setattr(Config, 'AUTH_PERMISSION_CACHE_TTL_SECONDS', 10)
    calls = []

    def _fetch(user_id):
        calls.append(user_id)
        return None

    monkeypatch.setattr(pc, '_fetch_permissions', _fetch)
    assert pc.resolve_permissions(9, ['fallback']) == ['fallback']
    assert pc.resolve_permissions(9, ['fallback']) == ['fallback']
    assert len(calls) == 2


def test_ttl_zero_disables_live_permissions(monkeypatch):
    monkeypatch.setattr(Config, 'AUTH_PERMISSION_CACHE_TTL_SECONDS', 0)
    calls = []
    monkeypatch.setattr(pc, '_fetch_permissions',
                        lambda uid: calls.append(uid) or ['x'])
    assert pc.resolve_permissions(1, ['fallback']) == ['fallback']
    assert calls == []
