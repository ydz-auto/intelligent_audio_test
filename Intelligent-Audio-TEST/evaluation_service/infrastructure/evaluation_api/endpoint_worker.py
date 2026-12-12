import time
import traceback
import queue
import threading
import json
import logging
# P1.4: TaskCase 改为通过 gRPC 调 task_service
from evaluation_service.infrastructure.acl import task_acl_repository
from evaluation_service.infrastructure.acl import algorithm_acl_repository
from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry
from evaluation_service.infrastructure.evaluation_mixin import EvaluationLoggerMixin
from shared.models.common_enums import DeviceType, FieldType, RedisKeyPrefix
from shared.utils.status_constants import EvaluationStatus
from shared.utils.config_manager import config_manager
from shared.utils.round_data_utils import normalize_round_output

logger = logging.getLogger(__name__)

# 用例评估终态：Redis 队列中的历史条目若对应用例已终结，丢弃不执行
_FINISHED_EVALUATION_STATUSES = frozenset({
    EvaluationStatus.COMPLETED,
    EvaluationStatus.FAILED,
    EvaluationStatus.STOPPED,
})


class EndpointWorker(EvaluationLoggerMixin):
    """
    端点Worker，负责消费端点任务队列并执行评估

    资源隔离 / 公平调度（本次改造）：
    - **按 task_type 隔离**：每类评估（interruption_metrics / reject_judge /
      turn_eval / env_judge ...）有独立队列与独立消费线程配额，长耗时类型
      无法再占满全部线程把短类型饿死；
    - **按 task_id 公平轮转**：同一 task_type 内按任务分桶（Redis 子队列 +
      任务索引），消费者随机/轮转取任务，单个大任务的几百条请求不会独占
      整类配额；
    - **队列持久化**：仍使用 Redis List。新 key：
        eval:queue:{endpoint}|{task_type}|{task_id}
        eval:queue:idx:{endpoint}|{task_type}
      旧 key eval:queue:{endpoint} 保留兼容，由 legacy 消费线程消费；
    - Redis 不可用时降级为内存 queue.Queue（此时退化为按 task_type 隔离，
      任务间公平轮转不生效）。
    """

    # 任务索引随机取任务的尝试次数上限（连续取到空桶时跳过）
    _REDIS_FAIR_PROBE = 16

    def __init__(self, endpoint_url, eval_service, max_timeout=30, max_concurrent=10,
                 task_concurrency=None, task_types=None):
        self.endpoint_url = endpoint_url
        self.eval_service = eval_service
        self.max_timeout = max_timeout
        self.max_concurrent = max_concurrent  # 默认/legacy 消费线程数

        # 按 task_type 的消费线程配额：{task_type: quota}
        self.task_concurrency = dict(task_concurrency or {})
        # 启动时预创建的 task_type（数量收敛，避免无任务类型也开线程）
        self._known_task_types = set(task_types or []) | set(self.task_concurrency)

        # 旧版单队列 key（兼容历史 Redis 数据）
        self._redis_queue_key = f"{RedisKeyPrefix.EVAL_QUEUE.value}:{endpoint_url}"
        # brpop 超时时间从配置读取
        self._brpop_timeout = config_manager.get_value('evaluation_service', 'redis_queue_brpop_timeout', 1)

        # 获取 Redis 客户端，失败时降级为内存队列
        self._redis_client = self._get_redis_client()
        self._use_redis_queue = self._redis_client is not None

        # 内存队列作为降级方案：legacy 单队列 + 按 task_type 的队列
        self.task_queue = queue.Queue()
        self._memory_queues = {}
        self._memory_queues_lock = threading.Lock()

        self.worker_threads = []  # 全部消费线程（兼容既有引用）
        self._consumer_threads = {}  # task_type -> [threads]
        self._consumer_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.completion_events = {}  # task_id -> threading.Event for completion signaling
        self.completion_events_lock = threading.Lock()
        self._log(level='INFO', content=(
            f"端点Worker已创建: {endpoint_url}, 超时时间: {max_timeout}秒, "
            f"并发配额: {self.task_concurrency or {'*': max_concurrent}}, "
            f"队列模式: {'Redis' if self._use_redis_queue else '内存'}"
        ))

    # ─────────── 队列 key / task_type 解析 ───────────

    def _index_key(self, task_type):
        """同一端点同一 task_type 的任务索引（成员为 task_id）"""
        return (f"{RedisKeyPrefix.EVAL_QUEUE.value}:idx:"
                f"{self.endpoint_url}|{task_type}")

    def _task_queue_key(self, task_type, task_id):
        """同一端点同一 task_type 下按任务分桶的持久化队列"""
        return (f"{RedisKeyPrefix.EVAL_QUEUE.value}:"
                f"{self.endpoint_url}|{task_type}|{task_id}")

    @staticmethod
    def resolve_task_type(task_data):
        """从任务数据解析评估类型（与 dispatch 分组口径一致：父类型优先）"""
        dim = (task_data or {}).get('representative_dim_data') or {}
        task_type = dim.get('parent_task_type_code') or dim.get('task_type_code')
        if not task_type:
            group_items = (task_data or {}).get('group_items') or []
            if group_items:
                first = group_items[0]
                first_dim = first[0] if isinstance(first, (list, tuple)) else first
                if isinstance(first_dim, dict):
                    task_type = (first_dim.get('parent_task_type_code')
                                 or first_dim.get('task_type_code'))
        return str(task_type) if task_type else 'unknown'

    def _quota_for(self, task_type):
        """某 task_type 的消费线程配额（未配置回落默认并发）"""
        if task_type is None:
            return max(1, int(self.max_concurrent or 1))
        value = self.task_concurrency.get(task_type, self.max_concurrent)
        try:
            return max(1, int(value or 1))
        except (TypeError, ValueError):
            return max(1, int(self.max_concurrent or 1))

    def _memory_queue(self, task_type):
        """获取（或创建）某 task_type 的内存降级队列"""
        with self._memory_queues_lock:
            if task_type is None:
                return self.task_queue
            if task_type not in self._memory_queues:
                self._memory_queues[task_type] = queue.Queue()
            return self._memory_queues[task_type]

    @staticmethod
    def _get_redis_client():
        """获取 Redis 客户端，不可用时返回 None 以触发降级"""
        try:
            from shared.utils.redis_pubsub import RedisPubSub
            client = RedisPubSub().redis_client
            client.ping()
            return client
        except Exception as e:
            logger.warning(f"Redis 不可用，端点队列降级为内存模式: {e}")
            return None

    def put_task(self, task_data):
        """将任务放入队列（按 task_type 隔离 + 按 task_id 分桶）"""
        task_type = self.resolve_task_type(task_data)
        task_id = str(task_data.get('task_id') if task_data.get('task_id') is not None else '0')
        self.ensure_consumer(task_type)

        if self._use_redis_queue:
            try:
                payload = json.dumps(task_data, ensure_ascii=False, default=str)
                pipe = self._redis_client.pipeline()
                # rpush + lpop 保持任务内 FIFO（与旧版 lpush + brpop 语义一致）
                pipe.rpush(self._task_queue_key(task_type, task_id), payload)
                pipe.sadd(self._index_key(task_type), task_id)
                pipe.execute()
                return
            except Exception as e:
                self._log(level='WARNING', content=f"Redis 队列写入失败，降级为内存队列: {e}")
                self._use_redis_queue = False
        self._memory_queue(task_type).put(task_data)

    def _redis_take_fair(self, task_type):
        """从该 task_type 的任务索引中公平取一个任务，空则抛 queue.Empty

        按 task_id 随机选取（长期公平），单任务时等价于普通 FIFO。
        并发下若任务桶已被其他线程取空，确认 llen=0 后才移除索引，
        避免把仍有待消费任务的 task_id 误删导致任务滞留。
        """
        index_key = self._index_key(task_type)
        for _ in range(self._REDIS_FAIR_PROBE):
            member = self._redis_client.srandmember(index_key)
            if member is None:
                raise queue.Empty
            if isinstance(member, bytes):
                member = member.decode('utf-8')
            queue_key = self._task_queue_key(task_type, member)
            raw = self._redis_client.lpop(queue_key)
            if raw is None:
                try:
                    if self._redis_client.llen(queue_key) == 0:
                        self._redis_client.srem(index_key, member)
                except Exception:
                    pass
                continue
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8')
            return json.loads(raw)
        raise queue.Empty

    def get_task(self, task_type=None, timeout=1.0):
        """从队列获取任务（Redis 优先，降级用内存队列）

        task_type 为空时走 legacy 单队列（兼容旧 Redis key 与既有调用方）；
        指定 task_type 时从该类型的按任务分桶队列中公平轮转取任务。

        Returns:
            dict: 任务数据

        Raises:
            queue.Empty: 队列为空或超时
        """
        if self._use_redis_queue:
            try:
                if task_type is not None:
                    return self._redis_take_fair(task_type)
                result = self._redis_client.brpop(self._redis_queue_key, timeout=int(self._brpop_timeout))
                if result is None:
                    raise queue.Empty
                # brpop 返回 (key, value) 元组
                _, task_json = result
                if isinstance(task_json, bytes):
                    task_json = task_json.decode('utf-8')
                return json.loads(task_json)
            except queue.Empty:
                raise
            except Exception as e:
                self._log(level='WARNING', content=f"Redis 队列读取失败，降级为内存队列: {e}")
                self._use_redis_queue = False
        return self._memory_queue(task_type).get(timeout=timeout)

    def task_done(self, task_type=None):
        """标记任务完成（内存队列需要 task_done，Redis 无操作）"""
        if not self._use_redis_queue:
            try:
                self._memory_queue(task_type).task_done()
            except ValueError:
                pass

    def _log(self, level, content, task_id=None, test_case_id=None, api_id=None, **kwargs):
        """重写以附加 endpoint 信息"""
        kwargs.setdefault('endpoint', self.endpoint_url)
        super()._log(level, content, task_id, test_case_id, api_id, **kwargs)

    def ensure_consumer(self, task_type):
        """确保某 task_type 的消费线程已启动（幂等）"""
        with self._consumer_lock:
            threads = self._consumer_threads.get(task_type) or []
            if any(t.is_alive() for t in threads):
                return
            quota = self._quota_for(task_type)
            suffix = task_type if task_type is not None else 'legacy'
            threads = []
            for i in range(quota):
                t = threading.Thread(
                    target=self._worker_loop,
                    kwargs={'task_type': task_type},
                    name=f"EndpointWorker-{self.endpoint_url[:24]}-{suffix}-{i}",
                    daemon=True,
                )
                t.start()
                threads.append(t)
            self._consumer_threads[task_type] = threads
            self.worker_threads.extend(threads)
            self._log(level='INFO', content=(
                f"端点Worker启动消费线程: {self.endpoint_url}, "
                f"task_type={suffix}, 线程数={quota}"))

    def start(self):
        """启动消费线程。

        已配置 task_type 时按需懒启动（put_task / 队列恢复时 ensure），避免
        空队列场景为每种类型常驻一批阻塞线程；无类型信息时启动 legacy 线程
        消费旧版单队列。
        """
        self.stop_event.clear()
        if not self._known_task_types:
            self.ensure_consumer(None)

    def stop(self):
        self.stop_event.set()
        for t in list(self.worker_threads):
            if t.is_alive():
                t.join(timeout=2)
        self._log(level='INFO', content=f"端点Worker已停止: {self.endpoint_url}")

    def _worker_loop(self, task_type=None):
        while not self.stop_event.is_set():
            try:
                task_data = self.get_task(task_type=task_type, timeout=1.0)
            except queue.Empty:
                # Redis 公平取任务是非阻塞的（srandmember/lpop），空队列时
                # 短暂退避，避免多消费线程空转打满 Redis/CPU
                time.sleep(0.5)
                continue
            except Exception as e:
                self._log(level='ERROR', content=f"端点Worker循环异常: {str(e)}")
                time.sleep(1)
                continue
            try:
                self._process_task(task_data)
            finally:
                self.task_done(task_type)

    def _process_task(self, task_data):
        """执行单条评估任务（各 task_type 消费线程共用主体）"""
        task_id = task_data.get('task_id')

        # INT-308：消费前核销 case 级取消标记——用例删除/任务停止取消的
        # 评估任务（含已入 Redis 持久化队列未消费的）丢弃不执行，结果不落库；
        # TaskCase 评估终态由取消方（删除/停止链路）统一处置，此处只丢任务
        _tc_id = str(task_data.get('test_case_id') or '')
        if _tc_id and eval_task_registry.is_case_cancelled(task_id, _tc_id):
            self._log(
                level='INFO',
                content=f"评估任务已被取消（用例删除/任务停止），丢弃不执行: "
                        f"TaskID={task_id}, TestCaseID={_tc_id}",
                task_id=task_id,
                test_case_id=_tc_id
            )
            return

        # 重启/失败残留守卫：用例评估已终结时，队列中的历史条目丢弃不执行，
        # 避免重复评分已完成的用例、抢占在跑任务的评估容量
        if _tc_id and self._is_case_eval_finished(task_id, _tc_id):
            self._log(
                level='INFO',
                content=f"用例评估已是终态，丢弃队列中的历史评估任务: "
                        f"TaskID={task_id}, TestCaseID={_tc_id}",
                task_id=task_id,
                test_case_id=_tc_id
            )
            return

        # INT-81：评估判定日志按轮次目录归档（无轮次的整体评估归 shared）
        from shared.logging import log_round
        with log_round(task_data.get('round_number')):
            try:
                self._log(
                    level='INFO',
                    content=f"端点Worker开始处理任务: TaskID={task_id}, ResultID={task_data['result_id']}, TestCaseID={task_data.get('test_case_id')}",
                    task_id=task_id,
                    test_case_id=task_data.get('test_case_id')
                )
                # 从 queued 改为 running，反映真实执行状态（P1.4: 通过 gRPC）
                try:
                    tc_rel_id = self.eval_service._resolve_tc_rel_id(
                        task_id, task_data.get('test_case_id'), task_data.get('result_id'))
                    tc_rels = task_acl_repository.get_task_case_by_ids(
                        task_id=task_id, case_ids=[str(task_data.get('test_case_id'))]
                    )
                    target = (next((r for r in tc_rels if r.id == tc_rel_id), tc_rels[0])
                              if tc_rel_id else (tc_rels[0] if tc_rels else None))
                    if target is not None and target.evaluation_status == EvaluationStatus.QUEUED:
                        task_acl_repository.update_task_case_status(
                            task_id=task_id,
                            case_id=str(task_data.get('test_case_id')),
                            evaluation_status=EvaluationStatus.RUNNING,
                            tc_rel_id=tc_rel_id,
                        )
                except Exception as e:
                    self._log(level='WARNING', content=f"更新评估状态为running失败: {str(e)}", task_id=task_id)
                self._execute_evaluation(**task_data)

                self._log(
                    level='INFO',
                    content=f"端点Worker完成任务: TaskID={task_id}, ResultID={task_data['result_id']}, TestCaseID={task_data.get('test_case_id')}",
                    task_id=task_id,
                    test_case_id=task_data.get('test_case_id')
                )
            except Exception as e:
                self._log(
                    level='ERROR',
                    content=f"端点Worker处理任务异常: {str(e)}\n{traceback.format_exc()}",
                    task_id=task_data.get('task_id'),
                    test_case_id=task_data.get('test_case_id')
                )
                # INT-116: 任务处理异常（含评估调用前置阶段失败）兜底落
                # failed 终态，杜绝用例永久停留 evaluating
                try:
                    self.eval_service.result_processor.mark_case_failed_if_active(
                        task_data.get('task_id'),
                        task_data.get('test_case_id'),
                        f"端点Worker处理任务异常: {str(e)}",
                        result_id=task_data.get('result_id'),
                    )
                    self._maybe_finalize_reeval(task_data.get('task_id'))
                except Exception as mark_err:
                    self._log(
                        level='ERROR',
                        content=f"评估异常兜底落终态失败: {str(mark_err)}",
                        task_id=task_data.get('task_id'),
                        test_case_id=task_data.get('test_case_id')
                    )
            finally:
                # 标记任务完成
                with self.completion_events_lock:
                    if task_id in self.completion_events:
                        self.completion_events[task_id].set()
                        del self.completion_events[task_id]

    def _is_case_eval_finished(self, task_id, test_case_id) -> bool:
        """用例评估是否已处于终态（completed/failed/stopped）。

        Redis 持久化队列在服务重启、任务失败后会残留历史条目；对应用例已终结
        时继续执行只会重复评分并抢占在跑任务的评估容量，故消费前丢弃。
        查询失败按未终态处理（宁可多执行，不误丢）。
        """
        try:
            tc_rels = task_acl_repository.get_task_case_by_ids(
                task_id=task_id, case_ids=[str(test_case_id)]
            )
        except Exception as e:
            self._log(
                level='WARNING',
                content=f"查询用例评估状态失败，按未终态继续执行: {str(e)}",
                task_id=task_id,
                test_case_id=test_case_id
            )
            return False

        statuses = {
            str(getattr(r, 'evaluation_status', '') or '').strip().lower()
            for r in (tc_rels or [])
        }
        statuses.discard('')
        return bool(statuses) and statuses <= _FINISHED_EVALUATION_STATUSES

    def _execute_evaluation(self, task_id, result_id, test_case_id, algorithm_result,
                           representative_dim_data, group_items, algorithm_type='translation',
                           device_type=DeviceType.HTTP_API.value, api_id=None, **kwargs):
        # INT-1757（C6b）：api_id 由 task_data 透传（test_results.api_id），
        # 字段定义/输出声明按该 API 实例作用域取；None 回落算法级默认。
        field_defs = algorithm_acl_repository.get_field_mappings(
            algorithm_type, api_id=api_id)
        # 按维度获取映射字段（多对一映射时不同维度可能映射不同 source）
        dim_id = representative_dim_data.get('id')
        # 输出字段键集合 = device ∪ api（INT-1747 / C0 §9.2）：API 独有输出字段
        # 也要进入输出字段展示/提取。**只**用于输出字段取值，不扩展到评估入参
        # 映射——入参仍只认 param_mappings。
        output_field_keys = list(dict.fromkeys(
            field_defs.get_mapped_device_output_field_keys(algorithm_type)
            + field_defs.get_mapped_api_output_field_keys(algorithm_type)
        ))

        eval_input_fields = field_defs.get_evaluation_input_fields(algorithm_type)

        # 1. 构建评估上下文（algo_results、context、input_params）
        payload = self._build_evaluation_context(
            task_id, test_case_id, algorithm_result, representative_dim_data,
            algorithm_type, output_field_keys, dim_id, eval_input_fields, kwargs,
            group_items, api_id=api_id
        )

        # 2. 准备API配置（endpoints, method, headers, dim_info, audio_field_names）
        endpoints, method, headers, dim_info, audio_field_names = self._prepare_api_config(
            representative_dim_data, group_items
        )

        dim_names = [item[0]['name'] for item in group_items]

        self._log(
            level='DEBUG',
            content=f"[_execute_evaluation] 接收到的 group_items 维度IDs: {[item[0]['id'] for item in group_items]}, 维度Names: {[item[0]['name'] for item in group_items]}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        # 3. 调用评估API
        resp_data = self._call_evaluation_api(
            task_id, test_case_id, endpoints, method, headers, payload,
            representative_dim_data, dim_names, dim_info, audio_field_names,
            result_id=result_id
        )

        # 4. 处理评估结果（成功/失败）
        self._process_evaluation_result(resp_data, group_items, task_id, test_case_id, result_id, payload, device_type)

    def _build_evaluation_context(self, task_id, test_case_id, algorithm_result, representative_dim_data,
                                  algorithm_type, output_field_keys, dim_id, eval_input_fields, kwargs,
                                  group_items=None, api_id=None):
        """构建评估上下文（包括algo_results、context、input_params），返回 payload"""
        self._log(
            level='DEBUG',
            content=f"[_execute_evaluation] 接收到的 representative_dim_data: id={representative_dim_data.get('id')}, name={representative_dim_data.get('name')}, task_type_code={representative_dim_data.get('task_type_code')}, api_settings_keys={list(representative_dim_data.get('api_settings', {}).keys()) if representative_dim_data.get('api_settings') else []}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        self._log(
            level='DEBUG',
            content=f"[_execute_evaluation] output_field_keys={output_field_keys}, algorithm_result_keys={list(algorithm_result.keys()) if isinstance(algorithm_result, dict) else 'not dict'}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        algo_results = {}
        if isinstance(algorithm_result, dict):
            # 多轮评估取值修正：单轮评估(round_number有值)取 rounds[round_number]，
            # 多轮整体(round_number=None)取 rounds[-1]，替代原来固定取 rounds[0]
            round_number = kwargs.get('round_number')
            rounds_data = algorithm_result.get('rounds', [])
            if rounds_data:
                idx = round_number if round_number is not None else -1
                # INT-123：API 多轮链 output 为纯文本串，归一为 dict 再取字段
                if 0 <= idx < len(rounds_data) and isinstance(rounds_data[idx], dict):
                    ref_output = normalize_round_output(rounds_data[idx].get('output'))
                else:
                    ref_output = {}
            else:
                ref_output = {}
            for key in output_field_keys:
                # 按维度优先取 dim 专属 key，回退到通用 key
                dim_key = f'{key}__dim_{dim_id}' if dim_id else None
                val = None
                if dim_key and ref_output:
                    val = ref_output.get(dim_key)
                if val is None:
                    val = algorithm_result.get(key)
                if val is None and ref_output:
                    val = ref_output.get(key)
                self._log(
                    level='DEBUG',
                    content=f"[algo_results] key={key}, dim_key={dim_key}, value={val}, value_type={type(val)}",
                    task_id=task_id,
                    test_case_id=test_case_id
                )
                # 保留 None 而非转为空串，让维度级默认值有机会覆盖
                algo_results[key] = val

        context = {
            "algorithm_result": algorithm_result,
            "algorithm_type": algorithm_type
        }

        # rounds_list from kwargs takes priority over algo_results['rounds']
        # because _build_rounds_list already mapped the fields properly for evaluation
        rounds_list_override = kwargs.pop('rounds', None)

        for key, value in algo_results.items():
            if key not in context:
                context[key] = value

        for field_key, field_info in eval_input_fields.items():
            field_type = field_info.get('type', FieldType.TEXT.value)
            field_value = kwargs.get(field_key)
            if field_value:
                if field_key in output_field_keys and field_key in context:
                    continue
                if isinstance(field_value, dict) and 'text' in field_value:
                    context[field_key] = field_value
                else:
                    context[field_key] = {
                        'value': field_value,
                        'field_type': field_type
                    }

        for key, value in kwargs.items():
            if key not in context:
                context[key] = value

        # Override rounds with the properly built rounds_list
        if rounds_list_override:
            context['rounds'] = rounds_list_override

        # 从维度 input_params 加载维度级配置（model/prompt 等）
        for inp in representative_dim_data.get('input_params', []):
            param_code = inp.get('param_code')
            default_val = inp.get('default_value')
            if param_code and default_val is not None:
                # 当 context 中没有该字段，或字段值为空字符串/None 时，用维度默认值覆盖
                existing_val = context.get(param_code)
                if existing_val is None or existing_val == '':
                    # default_value 是 JSON 格式的字符串，解析后放入 context
                    import json as _json
                    try:
                        context[param_code] = _json.loads(default_val)
                    except (ValueError, TypeError):
                        context[param_code] = default_val

        api_settings = representative_dim_data.get('api_settings') or {}
        body_template = api_settings.get('body_template')

        self._log(
            level='DEBUG',
            content=f"[_execute_evaluation] body_template={body_template}, context_keys={list(context.keys())}, output_field_keys={output_field_keys}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        payload = self.eval_service.api_client.build_payload(
            body_template, context, task_id=task_id, test_case_id=test_case_id,
            algorithm_type=algorithm_type, api_id=api_id)

        # 从 group_items 提取各子维度的 task_type_code，组成 sub_tasks 注入 payload
        # eval_server 的 TurnTakingCalculator 按 sub_tasks 只算选中的子维度
        sub_tasks = []
        for item in group_items:
            dim_data = item[0]
            tc_code = dim_data.get('task_type_code')
            if tc_code and tc_code not in sub_tasks:
                sub_tasks.append(tc_code)
        if sub_tasks:
            if isinstance(payload, dict):
                payload['sub_tasks'] = sub_tasks
            self._log(
                level='DEBUG',
                content=f"[sub_tasks] 从 group_items 提取: {sub_tasks}",
                task_id=task_id,
                test_case_id=test_case_id
            )

        return payload

    def _prepare_api_config(self, representative_dim_data, group_items):
        """准备API配置（endpoints, method, headers, dim_info, audio_field_names）

        3a: 从 group_items 提取各子维度的 task_type_code，组成 sub_tasks 注入 payload。
        dim_info.task_type_code 用主维度的 parent_task_type_code。
        """
        endpoints = representative_dim_data.get('api_endpoints', [])
        # 过滤掉 URL 为空的端点
        if isinstance(endpoints, list):
            endpoints = [ep for ep in endpoints if isinstance(ep, dict) and (ep.get('url') or ep.get('endpoint'))]
        if not endpoints and representative_dim_data.get('api_url'):
            endpoints = [{"url": representative_dim_data.get('api_url'), "name": "Master"}]

        api_settings = representative_dim_data.get('api_settings') or {}
        method = api_settings.get('method', 'POST')
        headers = api_settings.get('headers', {})

        # 从维度 input_params 提取 field_type='audio' 的字段名集合
        audio_field_names = {
            inp.get('param_code') for inp in representative_dim_data.get('input_params', [])
            if inp.get('field_type') == 'audio' and inp.get('param_code')
        }
        self._log(
            level='DEBUG',
            content=f"[audio_field_names] input_params={representative_dim_data.get('input_params', [])}, audio_field_names={audio_field_names}",
        )

        # dim_info.task_type_code 用主维度的 turn_taking（parent_task_type_code），
        # 子维度各自的 task_type_code 已通过 sub_tasks 传递
        dim_info = {
            'dimension_type': representative_dim_data.get('dimension_type', 'main'),
            'parent_dimension_id': representative_dim_data.get('parent_dimension_id'),
            'task_type_code': representative_dim_data.get('parent_task_type_code') or representative_dim_data.get('task_type_code')
        }

        return endpoints, method, headers, dim_info, audio_field_names

    def _call_evaluation_api(self, task_id, test_case_id, endpoints, method, headers, payload,
                            representative_dim_data, dim_names, dim_info, audio_field_names,
                            result_id=None):
        """调用评估API，返回 resp_data"""
        try:
            # 标记为calculating：payload已构建完成，即将提交给eval_server计算（P1.4: 通过 gRPC）
            try:
                tc_rel_id = self.eval_service._resolve_tc_rel_id(task_id, test_case_id, result_id)
                tc_rels = task_acl_repository.get_task_case_by_ids(
                    task_id=task_id, case_ids=[str(test_case_id)]
                )
                target = (next((r for r in tc_rels if r.id == tc_rel_id), tc_rels[0])
                          if tc_rel_id else (tc_rels[0] if tc_rels else None))
                if target is not None and target.evaluation_status == EvaluationStatus.RUNNING:
                    task_acl_repository.update_task_case_status(
                        task_id=task_id,
                        case_id=str(test_case_id),
                        evaluation_status=EvaluationStatus.CALCULATING,
                        tc_rel_id=tc_rel_id,
                    )
            except Exception as e:
                self._log(level='WARNING', content=f"更新评估状态为calculating失败: {str(e)}", task_id=task_id)

            selected_url, resp_data = self.eval_service.api_client.make_api_request_with_fallback(
                endpoints=endpoints,
                method=method,
                headers=headers,
                payload=payload,
                task_id=task_id,
                dim_names=dim_names,
                api_url=representative_dim_data.get('api_url'),
                test_case_id=test_case_id,
                dim_info=dim_info,
                audio_field_names=audio_field_names,
                # INT-2287：维度配置的 api_settings.timeout（毫秒）用作创建任务的出站超时
                api_settings=representative_dim_data.get('api_settings'),
            )
            return resp_data
        except Exception as e:
            # 异常时返回包含 __error__ 的 dict，由 _process_evaluation_result 统一处理
            return {"__error__": f"评估维度组异常: {str(e)}\n{traceback.format_exc()}"}

    def _process_evaluation_result(self, resp_data, group_items, task_id, test_case_id, result_id, payload, device_type):
        """处理评估结果（成功/失败）"""
        # INT-174：评估任务已被重新评估提交摘除（方案A）——结果按取消隔离，
        # 不写库、不推进用例状态，避免旧评估结果覆盖新评估
        if isinstance(resp_data, dict) and resp_data.get('__cancelled__'):
            self._log(
                level='INFO',
                content=f"评估任务已被重新评估取消，忽略本组评估结果: test_case_id={test_case_id}",
                task_id=task_id,
                test_case_id=test_case_id
            )
            return

        # INT-174（m1 硬化）：写库前二次核销取消标记——提交链路在「核销检查→返回
        # 结果→本方法落库」之间存在窄竞态窗口，取消晚于核销检查时旧结果仍可能
        # 落库覆盖新评估结果。携带 __eval_task_id__ 的成功结果在此复核一次。
        if isinstance(resp_data, dict):
            _consumed_eval_task_id = resp_data.pop('__eval_task_id__', None)
            if _consumed_eval_task_id:
                if eval_task_registry.is_cancelled(_consumed_eval_task_id):
                    self._log(
                        level='INFO',
                        content=f"评估任务在结果落库前被重新评估取消，忽略本组评估结果: test_case_id={test_case_id}",
                        task_id=task_id,
                        test_case_id=test_case_id
                    )
                    return

        # INT-308（m1 硬化，对齐 INT-174 口径）：落库前核销 case 级取消标记——
        # 用例删除/任务停止与「核销检查→结果落库」之间的窄竞态窗口，
        # 结果到达时用例已取消则丢弃，防"已删用例出评估结果"的幽灵数据
        if test_case_id and eval_task_registry.is_case_cancelled(task_id, str(test_case_id)):
            self._log(
                level='INFO',
                content=f"评估任务在结果落库前被取消（用例删除/任务停止），忽略本组评估结果: test_case_id={test_case_id}",
                task_id=task_id,
                test_case_id=test_case_id
            )
            return

        if resp_data and '__error__' not in resp_data:
            try:
                self.eval_service.result_processor.process_group_dimension_results(
                    resp_data=resp_data,
                    group_items=group_items,
                    task_id=task_id,
                    test_case_id=test_case_id,
                    result_id=result_id,
                    api_request_body=payload,
                    device_type=device_type
                )
                self._maybe_finalize_reeval(task_id)
            except Exception as e:
                # INT-116: 结果处理链路异常（本地 DB 写失败/状态推进失败等）原先
                # 只向外抛由 worker_loop 记日志，用例永久停留 evaluating；
                # 此处兜底落 failed 终态（仍活跃时才写，内联重试+延迟队列保落库）
                self._log(
                    level='ERROR',
                    content=f"评估结果处理异常: {str(e)}\n{traceback.format_exc()}",
                    task_id=task_id,
                    test_case_id=test_case_id
                )
                self.eval_service.result_processor.mark_case_failed_if_active(
                    task_id, test_case_id, f"评估结果处理异常: {str(e)}",
                    result_id=result_id,
                )
                self._maybe_finalize_reeval(task_id)
        else:
            error_msg = resp_data.get('__error__', '未知错误') if isinstance(resp_data, dict) else 'API 调用失败'
            self.eval_service.result_processor.update_all_dimensions_in_group_failed(
                group_items=group_items,
                error_message=error_msg,
                task_id=task_id,
                test_case_id=test_case_id,
                api_raw_response=resp_data,
                api_request_body=payload,
                result_id=result_id,
            )
            self._maybe_finalize_reeval(task_id)

    @staticmethod
    def _maybe_finalize_reeval(task_id):
        """INT-174：重新评估场景，用例评估到终态后检查任务是否可收敛为 completed。

        提交成功 ≠ 完成——任务终态由真实评估收敛驱动（提交成功置 running，
        所有用例评估到终态后由 ReevaluationExecutor.maybe_finalize 置 completed
        并释放重评队列）。普通执行链评估任务（running_task_id 不匹配）不受影响。
        """
        try:
            from evaluation_service.application.handlers.reevaluation_executor import ReevaluationExecutor
            ReevaluationExecutor.get_instance().maybe_finalize(task_id)
        except Exception:
            pass
