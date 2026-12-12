# -*- coding: utf-8 -*-
"""评估任务资源隔离 / 公平调度单测。

- EndpointWorker 按 task_type 隔离队列与消费线程配额，长耗时类型
  （interruption_metrics）不再占满全部线程把短类型（reject_judge）饿死；
- 同一 task_type 内按 task_id 分桶（eval:queue:{ep}|{type}|{task_id}），
  消费者通过任务索引轮转取任务，单个大任务不会独占整类配额；
- 旧队列 key eval:queue:{ep} 保持兼容。
"""
import os
import queue
import threading

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from evaluation_service.infrastructure.evaluation_api.endpoint_worker import EndpointWorker
from shared.models.common_enums import RedisKeyPrefix

_PREFIX = f"{RedisKeyPrefix.EVAL_QUEUE.value}:"
_ENDPOINT = 'http://ep:8888'


class _FakePipeline:
    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    def rpush(self, key, value):
        self._ops.append(('rpush', key, value))
        return self

    def sadd(self, key, member):
        self._ops.append(('sadd', key, member))
        return self

    def execute(self):
        for op, key, value in self._ops:
            if op == 'rpush':
                self._redis.lists.setdefault(key, []).append(value)
            else:
                self._redis.sets.setdefault(key, set()).add(value)
        return [True] * len(self._ops)


class _FakeRedis:
    def __init__(self):
        self.lists = {}
        self.sets = {}

    def ping(self):
        return True

    def pipeline(self):
        return _FakePipeline(self)

    def srandmember(self, key):
        members = sorted(self.sets.get(key) or [])
        return members[0] if members else None

    def lpop(self, key):
        values = self.lists.get(key) or []
        return values.pop(0) if values else None

    def brpop(self, key, timeout=1):
        values = self.lists.get(key) or []
        return (key, values.pop(0)) if values else None

    def llen(self, key):
        return len(self.lists.get(key) or [])

    def srem(self, key, member):
        self.sets.get(key, set()).discard(member)


def _worker(redis_client=None, task_concurrency=None):
    worker = EndpointWorker.__new__(EndpointWorker)
    worker.endpoint_url = _ENDPOINT
    worker.eval_service = object()
    worker.max_timeout = 30
    worker.max_concurrent = 4
    worker.task_concurrency = task_concurrency or {
        'interruption_metrics': 2, 'reject_judge': 1}
    worker._known_task_types = set()
    worker._redis_queue_key = f"{_PREFIX}{_ENDPOINT}"
    worker._brpop_timeout = 1
    worker._redis_client = redis_client
    worker._use_redis_queue = redis_client is not None
    worker.task_queue = queue.Queue()
    worker._memory_queues = {}
    worker._memory_queues_lock = threading.Lock()
    worker.worker_threads = []
    worker._consumer_threads = {}
    worker._consumer_lock = threading.Lock()
    worker.stop_event = threading.Event()
    worker.completion_events = {}
    worker.completion_events_lock = threading.Lock()
    worker._log = lambda *args, **kwargs: None
    return worker


def _task(task_id, task_type, case_id='c1'):
    return {
        'task_id': task_id,
        'test_case_id': case_id,
        'result_id': task_id * 10,
        'representative_dim_data': {'task_type_code': task_type},
    }


def test_resolve_task_type_prefers_parent():
    data = {'representative_dim_data': {
        'task_type_code': 'tor', 'parent_task_type_code': 'turn_taking'}}
    assert EndpointWorker.resolve_task_type(data) == 'turn_taking'


def _no_consumer(worker):
    """put_task 会用 ensure_consumer 拉起真实线程；队列断言类测试禁用它"""
    worker.ensure_consumer = lambda task_type: None
    return worker


def test_redis_keys_isolated_by_type_and_task():
    redis = _FakeRedis()
    worker = _no_consumer(_worker(redis))
    worker._known_task_types = {'interruption_metrics', 'reject_judge'}

    worker.put_task(_task(541, 'interruption_metrics', 'c1'))
    worker.put_task(_task(541, 'interruption_metrics', 'c4'))
    worker.put_task(_task(541, 'reject_judge', 'c2'))
    worker.put_task(_task(542, 'interruption_metrics', 'c3'))

    assert redis.llen(f"{_PREFIX}{_ENDPOINT}|interruption_metrics|541") == 2
    assert redis.llen(f"{_PREFIX}{_ENDPOINT}|interruption_metrics|542") == 1
    assert redis.llen(f"{_PREFIX}{_ENDPOINT}|reject_judge|541") == 1
    assert redis.sets[f"{_PREFIX}idx:{_ENDPOINT}|interruption_metrics"] == {'541', '542'}
    assert redis.sets[f"{_PREFIX}idx:{_ENDPOINT}|reject_judge"] == {'541'}


def test_get_task_covers_all_tasks_fairly():
    """同一类型内多个任务都能被消费，不会只取先入队的任务"""
    redis = _FakeRedis()
    worker = _no_consumer(_worker(redis))
    worker._known_task_types = {'interruption_metrics'}

    worker.put_task(_task(1, 'interruption_metrics', 'a'))
    worker.put_task(_task(1, 'interruption_metrics', 'b'))
    worker.put_task(_task(2, 'interruption_metrics', 'c'))

    seen = set()
    for _ in range(3):
        seen.add(worker.get_task(task_type='interruption_metrics')['task_id'])
    assert seen == {1, 2}
    # 三个任务全部取完后索引被清理，队列为空
    with pytest.raises(queue.Empty):
        worker.get_task(task_type='interruption_metrics')
    assert not redis.sets.get(f'{_PREFIX}idx:{_ENDPOINT}|interruption_metrics')


def test_legacy_queue_key_still_consumed():
    """旧版单队列 key 仍可由 legacy 消费线程读取（升级兼容）"""
    redis = _FakeRedis()
    redis.lists[f'{_PREFIX}{_ENDPOINT}'] = ['{"task_id": 9, "test_case_id": "legacy"}']
    worker = _worker(redis)

    task = worker.get_task(task_type=None)
    assert task['task_id'] == 9


def test_memory_queues_isolated_by_type():
    """Redis 不可用降级内存队列时，仍按 task_type 隔离"""
    worker = _no_consumer(_worker(redis_client=None))
    worker.put_task(_task(1, 'interruption_metrics'))
    worker.put_task(_task(1, 'reject_judge'))

    assert worker._memory_queue('interruption_metrics').qsize() == 1
    assert worker._memory_queue('reject_judge').qsize() == 1
    assert worker.get_task(task_type='reject_judge')['representative_dim_data'][
        'task_type_code'] == 'reject_judge'


def test_consumer_quota_per_task_type():
    """每种 task_type 按维度配置的 max_process 启动独立数量消费线程"""
    worker = _worker(redis_client=None)
    stop = threading.Event()

    def _blocked_loop(task_type=None):
        stop.wait(5)

    worker._worker_loop = _blocked_loop

    worker.ensure_consumer('interruption_metrics')
    worker.ensure_consumer('reject_judge')
    worker.ensure_consumer('interruption_metrics')  # 幂等，不重复启动

    assert len(worker._consumer_threads['interruption_metrics']) == 2
    assert len(worker._consumer_threads['reject_judge']) == 1
    assert len(worker.worker_threads) == 3
    stop.set()
