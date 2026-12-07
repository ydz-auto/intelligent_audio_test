# -*- coding: utf-8 -*-
"""评估服务重启后恢复 Redis 待消费队列。

端点 Worker 原本只在评估 dispatch 时懒创建，服务重启后不会恢复
eval:queue:* 中的未消费条目（任务执行中的评估会一直滞留）。
WorkerManagementMixin._recover_pending_endpoint_queues 在启动时扫描
非空队列并补建 Worker。

纯单测：不触 DB/gRPC/真实 Redis。
"""
import os
import threading

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from unittest.mock import patch

from evaluation_service.infrastructure.evaluation_api.worker_management import (
    WorkerManagementMixin,
)
from shared.models.common_enums import RedisKeyPrefix


class _FakeRedis:
    def __init__(self, lengths):
        # endpoint_url -> 队列长度
        self.lengths = lengths
        self.pinged = False

    def ping(self):
        self.pinged = True
        return True

    def scan_iter(self, match=None, count=None):
        prefix = match.rstrip('*') if match else ''
        for endpoint_url in self.lengths:
            yield f'{prefix}{endpoint_url}'.encode('utf-8')

    def llen(self, key):
        prefix = f'{RedisKeyPrefix.EVAL_QUEUE.value}:'
        if isinstance(key, bytes):
            key = key.decode('utf-8')
        endpoint_url = key[len(prefix):] if key.startswith(prefix) else key
        return self.lengths[endpoint_url]


class _Host(WorkerManagementMixin):
    """最小宿主：跳过 __init__ 组合，只验证恢复逻辑。"""

    def __init__(self, params=None):
        self.endpoint_workers = {}
        self.endpoint_workers_lock = threading.Lock()
        self._endpoint_worker_params = params or {}
        self.logs = []
        self.created = []

    def _log(self, **kwargs):
        self.logs.append(kwargs)

    def _get_or_create_worker(self, endpoint_url, dim_data):
        self.created.append((endpoint_url, dim_data))
        worker = object()
        self.endpoint_workers[endpoint_url] = worker
        return worker


def _patch_redis(fake):
    class _StubPubSub:
        def __init__(self):
            self.redis_client = fake

    return patch('shared.utils.redis_pubsub.RedisPubSub', _StubPubSub)


def test_recovers_only_non_empty_queues():
    """非空队列补建 Worker；空队列跳过。"""
    host = _Host()
    fake = _FakeRedis({
        'http://eval-a:8888': 3,
        'http://eval-b:8888': 0,
    })
    with _patch_redis(fake):
        host._recover_pending_endpoint_queues()

    assert fake.pinged is True
    assert [url for url, _ in host.created] == ['http://eval-a:8888']
    assert any('恢复端点待消费评估队列' in str(log.get('content')) for log in host.logs)
    assert any('共恢复 1 个端点Worker' in str(log.get('content')) for log in host.logs)


def test_existing_worker_not_recreated():
    """已预创建 Worker 的端点不重复创建。"""
    host = _Host()
    host.endpoint_workers['http://eval-a:8888'] = object()
    fake = _FakeRedis({'http://eval-a:8888': 5})

    with _patch_redis(fake):
        host._recover_pending_endpoint_queues()

    assert host.created == []


def test_recovery_uses_preloaded_endpoint_params():
    """恢复时复用预加载的超时/并发参数，避免回落到 30s 默认值。"""
    host = _Host(params={'http://eval-a:8888': {'max_timeout': 120, 'max_concurrent': 4}})
    fake = _FakeRedis({'http://eval-a:8888': 1})

    with _patch_redis(fake):
        host._recover_pending_endpoint_queues()

    assert len(host.created) == 1
    endpoint_url, dim_data = host.created[0]
    assert endpoint_url == 'http://eval-a:8888'
    endpoint_item = dim_data['api_endpoints'][0]
    assert endpoint_item['url'] == 'http://eval-a:8888'
    assert endpoint_item['max_timeout'] == 120
    assert endpoint_item['max_process'] == 4


def test_redis_unavailable_skips_without_raising():
    """Redis 不可用：记录告警并跳过，不阻塞服务启动。"""
    host = _Host()

    class _BrokenPubSub:
        def __init__(self):
            raise RuntimeError('redis down')

    with patch('shared.utils.redis_pubsub.RedisPubSub', _BrokenPubSub):
        host._recover_pending_endpoint_queues()

    assert host.created == []
    assert any('启动恢复评估队列跳过' in str(log.get('content')) for log in host.logs)
