# -*- coding: utf-8 -*-
"""Worker 管理混入：初始化、端点 Worker 创建/预加载、关闭（Infrastructure 层）

P0-1 DDD 改造：从 domain/services/ 移至 infrastructure/。
线程池、端点 Worker 生命周期管理是基础设施逻辑，不属于 Domain 层。
"""
import threading
from threading import Lock

from evaluation_service.domain.services.endpoint_helpers import get_endpoint_url, get_endpoint_field
from shared.constants.evaluation_dimension import is_llm_judge_dimension
from shared.models.common_enums import RedisKeyPrefix


class WorkerManagementMixin:
    """端点 Worker 的生命周期管理（初始化、创建、预加载、关闭）"""

    def __init__(self, **kwargs):
        self.current_test_case_id = None

        self._log(
            level='info',
            content='开始初始化评估服务',
            category='system'
        )

        self.api_cache = {}
        self.global_lock = Lock()

        from evaluation_service.infrastructure.evaluation_api.evaluation_api_client import evaluationApiClient
        from evaluation_service.infrastructure.persistence.evaluation_result_processor import EvaluationResultProcessor

        self.api_client = evaluationApiClient()
        self.result_processor = EvaluationResultProcessor()

        self.endpoint_workers = {}
        self.endpoint_workers_lock = Lock()
        self.stop_event = threading.Event()
        # 端点 URL -> 预创建参数（启动恢复队列时复用正确超时/并发）
        self._endpoint_worker_params = {}

        self._load_all_endpoint_configs()

        self.api_client.init_thread_pool()

        # 端点 Worker 原本只在评估 dispatch 时懒创建，重启后 Redis 中残留的
        # 待消费评估不会被消费（直到该端点再次有 dispatch）。启动时补建。
        self._recover_pending_endpoint_queues()

        self._log(
            level='info',
            content='评估服务初始化完成 (多端点Worker架构)',
            category='system'
        )
        super().__init__(**kwargs)

    def _get_timeout_from_dim_config(self, dim_data, default_timeout=30):
        # 'or {}' 兜底显式 null（JSON null → None）：get(key, {}) 只能兜住键缺失
        api_settings = dim_data.get('api_settings') or {}

        # INT-1671：LLM 判分维度判定与读模型 / AI 复核同源（shared 谓词）。
        # 有意行为变更：task_type_code 含 llm_judge 但 dimension_type 非 'llm_judge'
        # 的维度（如活体 id=164 high_freq_llm_judge）超时由「timeout 或 30」改为
        # 「timeout 或 120（LLM 裁判默认）」。
        if is_llm_judge_dimension(
                task_type_code=dim_data.get('task_type_code'),
                dimension_type=dim_data.get('dimension_type')):
            return api_settings.get('timeout', 120)

        timeout = api_settings.get('timeout')
        if timeout:
            return timeout

        endpoints = dim_data.get('api_endpoints', [])
        if endpoints and isinstance(endpoints, list) and len(endpoints) > 0:
            endpoint_item = endpoints[0]
            timeout = get_endpoint_field(endpoint_item, 'max_timeout', 'maxTimeout')
            if timeout:
                return timeout

        api_url = dim_data.get('api_url')
        if api_url:
            for endpoint_url, worker in self.endpoint_workers.items():
                if endpoint_url == api_url:
                    return worker.max_timeout

        return default_timeout

    def _get_or_create_worker(self, endpoint_url, dim_data):
        with self.endpoint_workers_lock:
            if endpoint_url not in self.endpoint_workers:
                max_timeout = self._get_timeout_from_dim_config(dim_data, 30)
                endpoints = dim_data.get('api_endpoints', [])
                # 并发参数配置化：端点未配置并发数时用 api_client 默认值
                max_concurrent = self.api_client.default_max_concurrent
                if endpoints and isinstance(endpoints, list) and len(endpoints) > 0:
                    endpoint_item = endpoints[0]
                    max_concurrent = get_endpoint_field(endpoint_item, 'max_process', 'maxProcess', self.api_client.default_max_concurrent)
                if endpoint_url in self.api_client.endpoint_configs:
                    max_concurrent = self.api_client.endpoint_configs[endpoint_url]
                from evaluation_service.infrastructure.evaluation_api.endpoint_worker import EndpointWorker
                worker = EndpointWorker(endpoint_url, self, max_timeout=max_timeout, max_concurrent=max_concurrent)
                self.endpoint_workers[endpoint_url] = worker
                worker.start()
                self._log(
                    level='INFO',
                    content=f"为端点创建新Worker: {endpoint_url}, 超时: {max_timeout}秒, 并发: {max_concurrent}"
                )
            return self.endpoint_workers[endpoint_url]

    def _load_all_endpoint_configs(self):
        """从 Repository 加载全部维度端点配置并预创建端点 Worker。

        INT-1691：本方法在 lifespan（主线程）与维度配置热更新订阅线程
        （DimensionConfigSub，长驻）上执行，属纯读路径。读后必须结束事务，
        否则订阅线程会把「空事务 + dimensions ACCESS SHARE」带到下一次事件，
        挡住迁移 DDL。结束事务放在 finally，异常路径也不遗留。
        """
        from shared.models.database import end_read_transaction
        try:
            from evaluation_service.infrastructure.evaluation_api.endpoint_worker import EndpointWorker
            from evaluation_service.infrastructure.persistence.evaluation_dimension_repository import (
                evaluation_dimension_repository,
            )
            dimension_aggregates = evaluation_dimension_repository.list_all_endpoint_dimensions()
            self.api_client.load_endpoint_configs(dimension_aggregates)
            self._log(level='info', content=f"已从 Repository 加载 {len(dimension_aggregates)} 个维度的端点配置", category='system')

            for agg in dimension_aggregates:
                snap = agg.snapshot
                if snap.api_endpoints and isinstance(snap.api_endpoints, list):
                    for endpoint_item in snap.api_endpoints:
                        endpoint_url = get_endpoint_url(endpoint_item)
                        if endpoint_url:
                            timeout = get_endpoint_field(endpoint_item, 'max_timeout', 'maxTimeout', 30)
                            # 并发参数配置化：预创建时也读取端点配置的并发数
                            max_concurrent = get_endpoint_field(endpoint_item, 'max_process', 'maxProcess', self.api_client.default_max_concurrent)
                            params_map = getattr(self, '_endpoint_worker_params', None)
                            if params_map is not None:
                                params_map[endpoint_url] = {
                                    'max_timeout': timeout,
                                    'max_concurrent': max_concurrent,
                                }
                            if endpoint_url not in self.endpoint_workers:
                                worker = EndpointWorker(endpoint_url, self, max_timeout=timeout, max_concurrent=max_concurrent)
                                self.endpoint_workers[endpoint_url] = worker
                                worker.start()
                                self._log(
                                    level='INFO',
                                    content=f"预创建端点Worker: {endpoint_url}, 超时: {timeout}秒, 并发: {max_concurrent}"
                                )
        except Exception as e:
            self._log(level='error', content=f"加载维度配置失败: {str(e)}", category='system')
        finally:
            end_read_transaction()

    def _recover_pending_endpoint_queues(self):
        """启动时恢复 Redis 中仍有待消费条目的端点队列。

        端点 Worker 只在评估 dispatch 时懒创建，服务重启后不会自动恢复，
        重启前已入队但未消费的评估会滞留在 eval:queue:*，直到该端点再次
        有 dispatch。启动时扫描非空队列并补建 Worker，让残留条目按正常
        流程消费（终态用例条目由端点 Worker 的终态守卫丢弃）。
        """
        try:
            from shared.utils.redis_pubsub import RedisPubSub
            client = RedisPubSub().redis_client
            client.ping()
        except Exception as e:
            self._log(level='WARNING', content=f"启动恢复评估队列跳过：Redis 不可用: {e}", category='system')
            return

        prefix = f"{RedisKeyPrefix.EVAL_QUEUE.value}:"
        recovered = 0
        try:
            for key in client.scan_iter(match=f"{prefix}*", count=100):
                key_str = key.decode('utf-8') if isinstance(key, bytes) else str(key)
                endpoint_url = key_str[len(prefix):]
                if not endpoint_url:
                    continue
                pending = client.llen(key_str)
                if not pending:
                    continue
                with self.endpoint_workers_lock:
                    if endpoint_url in self.endpoint_workers:
                        continue
                self._get_or_create_worker(endpoint_url, self._build_recovery_dim_data(endpoint_url))
                recovered += 1
                self._log(
                    level='INFO',
                    content=f"恢复端点待消费评估队列: {endpoint_url}, 待消费: {pending} 条",
                    category='system'
                )
        except Exception as e:
            self._log(level='error', content=f"启动恢复评估队列失败: {str(e)}", category='system')
            return

        if recovered:
            self._log(level='info', content=f"启动恢复完成，共恢复 {recovered} 个端点Worker", category='system')

    def _build_recovery_dim_data(self, endpoint_url):
        """用预加载到的端点参数构造 dim_data，供 _get_or_create_worker 复用。"""
        params = getattr(self, '_endpoint_worker_params', {}).get(endpoint_url) or {}
        endpoint_item = {'url': endpoint_url}
        if params.get('max_timeout'):
            endpoint_item['max_timeout'] = params['max_timeout']
        if params.get('max_concurrent'):
            endpoint_item['max_process'] = params['max_concurrent']
        return {'api_endpoints': [endpoint_item]}

    def reload_endpoint_configs(self):
        """热加载维度端点配置（订阅 DimensionConfigChanged 事件后调用）。

        复用 _load_all_endpoint_configs 的加载逻辑：重新从 Repository 拉取维度，
        刷新 api_client 端点配置并补建新端点的 EndpointWorker。
        已存在的 EndpointWorker 不会被销毁重建（避免中断在跑任务），仅新增缺失端点。
        """
        self._log(level='info', content='收到维度配置变更事件，开始热加载端点配置', category='system')
        self._load_all_endpoint_configs()
        self._log(level='info', content='端点配置热加载完成', category='system')

    def shutdown(self):
        self._log(level='info', content='开始关闭评估服务', category='system')

        self.stop_event.set()

        with self.endpoint_workers_lock:
            for endpoint_url, worker in self.endpoint_workers.items():
                worker.stop()
            self.endpoint_workers.clear()

        if self.api_client.thread_pool and not self.api_client.thread_pool._shutdown:
            try:
                self.api_client.thread_pool.shutdown(wait=True)
                self._log(level='info', content='评估服务线程池已关闭', category='system')
            except Exception as e:
                self._log(level='ERROR', content=f'关闭线程池失败: {str(e)}', category='system')

        self._log(level='info', content='评估服务已关闭', category='system')
