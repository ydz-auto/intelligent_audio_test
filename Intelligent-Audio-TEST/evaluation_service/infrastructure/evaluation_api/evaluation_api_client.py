import os
import time
import traceback
import json
import random
import threading
import requests
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from evaluation_service.config.config import Config
from evaluation_service.domain.services.evaluation_utils import render_body_template
from evaluation_service.domain.services.endpoint_helpers import get_api_timeout_seconds
from evaluation_service.infrastructure.evaluation_api.api_request_handler import (
    ApiRequestHandler,
    AudioAddressResolutionError,
)
from evaluation_service.infrastructure.evaluation_api.payload_builder import PayloadBuilder
from evaluation_service.infrastructure.evaluation_mixin import EvaluationLoggerMixin, get_endpoint_url, get_endpoint_field
from shared.utils.config_manager import config_manager
from shared.utils.distributed_coordinator import DistributedSemaphore
from shared.models.common_enums import RedisKeyPrefix, EvalErrorKind


class evaluationApiClient(ApiRequestHandler, PayloadBuilder, EvaluationLoggerMixin):
    """
    评估API客户端，负责管理端点配置、并发控制和API请求

    继承 ApiRequestHandler（HTTP请求+异步任务流程）和 PayloadBuilder（Payload构建），
    对外保持原有接口不变。
    """

    def __init__(self):
        self.endpoint_semaphores = {}  # 并发信号量 {(endpoint, task_type): Semaphore}
        self.endpoint_configs = {}  # 端点配置缓存 {endpoint: max_process}
        # 资源隔离：按 (endpoint, task_type) 记录独立并发配额
        self.endpoint_task_configs = {}  # {(endpoint, task_type): max_process}
        self.thread_pool = None  # 全局线程池，动态创建
        self.global_lock = Lock()  # 全局锁，用于保护端点资源创建

        # 从统一配置文件加载并发配置
        self.max_queue_size = config_manager.get_value('evaluation_service', 'max_queue_size', 100)  # 每个端点的最大队列长度
        self.max_wait_time = config_manager.get_value('evaluation_service', 'max_wait_time', 30)  # 任务在队列中的最大等待时间（秒）
        # 并发参数配置化：端点未配置并发数时的默认值
        self.default_max_concurrent = config_manager.get_value('evaluation_service', 'default_max_concurrent', 10)

    def load_endpoint_configs(self, dimensions):
        """
        从维度数据加载端点配置
        """
        try:
            all_endpoints = []
            for dim in dimensions:
                snap = dim.snapshot if hasattr(dim, 'snapshot') else dim
                endpoints = getattr(snap, 'api_endpoints', None)
                if endpoints is None:
                    endpoints = getattr(dim, 'api_endpoints', [])
                task_type = getattr(snap, 'task_type_code', None)
                if not isinstance(endpoints, list):
                    endpoints = []

                valid_endpoints = [ep for ep in endpoints if get_endpoint_url(ep)]
                if valid_endpoints:
                    all_endpoints.extend((ep, task_type) for ep in valid_endpoints)
                    continue

                # 维度常把 api_endpoints 里的 url 留空、用维度 api_url 作为实际
                # 评估端点（如 host.docker.internal:18888）。此时仍要用
                # api_endpoints 上的 max_process 注册 task_type 并发配额，
                # 否则资源隔离配置全部回退默认值（端点/任务类型饿死仍会发生）。
                api_url = (getattr(snap, 'api_url', None)
                           or getattr(dim, 'api_url', None))
                if not api_url:
                    continue
                process_values = [
                    get_endpoint_field(ep, 'max_process', 'maxProcess', None)
                    for ep in endpoints
                ]
                process_values = [v for v in process_values if v]
                fallback_item = {
                    'url': api_url,
                    'max_process': (max(process_values) if process_values
                                    else self.default_max_concurrent),
                }
                all_endpoints.append((fallback_item, task_type))

            with self.global_lock:
                for endpoint_item, task_type in all_endpoints:
                    endpoint_url = get_endpoint_url(endpoint_item)
                    if endpoint_url:
                        # 同一端点可能被多个维度引用且各维度 max_process 不同
                        # （音频维度=5 限流、非音频维度=30 放开），取最大值作为
                        # 端点总消费能力。
                        max_process = get_endpoint_field(endpoint_item, 'max_process', 'maxProcess', self.default_max_concurrent)
                        existing = self.endpoint_configs.get(endpoint_url)
                        if existing is None:
                            self.endpoint_configs[endpoint_url] = max_process
                            self._log(
                                level='debug',
                                category='system',
                                content=f'加载端点配置: {endpoint_url} | 最大并发数: {max_process}'
                            )
                        elif max_process > existing:
                            self.endpoint_configs[endpoint_url] = max_process
                            self._log(
                                level='debug',
                                category='system',
                                content=f'更新端点配置(取最大并发): {endpoint_url} | 最大并发数: {max_process}'
                            )
                        # 资源隔离：记录每个 task_type 的独立并发配额
                        if task_type:
                            task_key = (endpoint_url, str(task_type))
                            prev = self.endpoint_task_configs.get(task_key)
                            if prev is None or max_process > prev:
                                self.endpoint_task_configs[task_key] = max_process
                                self._log(
                                    level='debug',
                                    category='system',
                                    content=(f'加载 task_type 并发配置: {endpoint_url} | '
                                             f'task_type={task_type} | 最大并发数: {max_process}')
                                )
        except Exception as e:
            stack_trace = traceback.format_exc()
            self._log(
                level='ERROR',
                category='system',
                content=f'加载端点配置失败: {str(e)} 堆栈信息: {stack_trace}'
            )

    def get_task_concurrency(self, endpoint_url):
        """某端点下各 task_type 的独立并发配额 {task_type: max_process}"""
        return {task_type: max_process
                for (endpoint, task_type), max_process in self.endpoint_task_configs.items()
                if endpoint == endpoint_url}

    def get_endpoint_task_types(self, endpoint_url):
        """某端点已配置的 task_type 列表（用于预创建隔离消费线程）"""
        return sorted({task_type for (endpoint, task_type) in self.endpoint_task_configs
                       if endpoint == endpoint_url})

    def _max_process_for(self, endpoint, task_type=None):
        """取并发配额：优先 task_type 独立配额，回落端点总配额"""
        if task_type:
            value = self.endpoint_task_configs.get((endpoint, str(task_type)))
            if value:
                return value
        return self.endpoint_configs.get(endpoint, self.default_max_concurrent)

    def init_thread_pool(self):
        """
        初始化线程池，使用加载的端点配置
        """
        try:
            with self.global_lock:
                # 检查解释器是否正在关闭
                import sys
                if hasattr(sys, 'is_finalizing') and sys.is_finalizing():
                    return

                # 计算总并发数
                total_concurrent = sum(self.endpoint_configs.values()) if self.endpoint_configs else 10

                # 仅当线程池不存在或已关闭时创建新线程池
                if self.thread_pool is None or self.thread_pool._shutdown:
                    self.thread_pool = ThreadPoolExecutor(
                        max_workers=total_concurrent,
                        thread_name_prefix="EvaluationThread-"
                    )
                    self._log(
                        level='info',
                        category='system',
                        content=f'初始化线程池，最大工作线程数: {total_concurrent}'
                    )
        except Exception as e:
            stack_trace = traceback.format_exc()
            self._log(
                level='ERROR',
                category='system',
                content=f'初始化线程池失败: {str(e)} 堆栈信息: {stack_trace}'
            )

    def _get_or_create_semaphore(self, endpoint, max_process, task_type=None):
        """获取或创建端点（可按 task_type 隔离）的分布式信号量

        Phase 3.3 改造：使用 DistributedSemaphore 替代 threading.Semaphore。
        DistributedSemaphore 内部基于 Redis Lua 原子 INCR/DECR 实现，
        Redis 不可用/异常时自动降级为进程内信号量兜底，并发限制不失效。

        资源隔离：task_type 非空时使用独立 key 与独立配额，避免长耗时类型
        （interruption_metrics）占满端点总并发把短类型（reject_judge）饿死。

        Args:
            endpoint: 端点URL
            max_process: 最大并发数
            task_type: 评估类型（可选，None 时为端点级共享配额）

        Returns:
            DistributedSemaphore: 分布式信号量实例
        """
        cache_key = (endpoint, task_type)
        with self.global_lock:
            if cache_key not in self.endpoint_semaphores:
                sem_key = f"{RedisKeyPrefix.EVAL_SEMAPHORE.value}:{endpoint}"
                if task_type:
                    sem_key = f"{sem_key}:{task_type}"
                self.endpoint_semaphores[cache_key] = DistributedSemaphore(
                    key=sem_key,
                    max_count=max_process
                )
                self._log(
                    level='DEBUG',
                    category='system',
                    content=(f'为端点 {endpoint} 创建分布式信号量(key={sem_key})，'
                             f'最大并发数: {max_process}, task_type={task_type or "*"}')
                )
            return self.endpoint_semaphores[cache_key]

    def acquire_endpoint_slot(self, endpoint, timeout=None, task_type=None):
        """获取端点（task_type 可隔离）的并发槽位，使用分布式信号量实现

        Args:
            endpoint: 端点URL
            timeout: 最大等待时间（秒），None表示使用默认值
            task_type: 评估类型（可选）；传入时使用该类型的独立配额

        Returns:
            bool: 是否成功获取槽位
        """
        wait_timeout = timeout or self.max_wait_time

        with self.global_lock:
            if endpoint not in self.endpoint_configs:
                # 并发参数配置化：未配置的端点用默认并发数
                self.endpoint_configs[endpoint] = self.default_max_concurrent

        max_process = self._max_process_for(endpoint, task_type)
        semaphore = self._get_or_create_semaphore(endpoint, max_process, task_type)

        try:
            # DistributedSemaphore.acquire 内部自带降级逻辑：
            # Redis 不可用/异常时降级为进程内信号量兜底，并发限制不失效
            acquired = semaphore.acquire(timeout=int(wait_timeout))
            if acquired:
                return True
        except Exception as e:
            self._log(
                level='WARNING',
                category='system',
                content=f'端点 {endpoint} 分布式信号量获取异常: {e}'
            )

        return False

    def release_endpoint_slot(self, endpoint, task_type=None):
        """释放端点（task_type 可隔离）的并发槽位"""
        semaphore = self.endpoint_semaphores.get((endpoint, task_type))
        if semaphore is not None:
            try:
                semaphore.release()
            except Exception as e:
                self._log(
                    level='WARNING',
                    category='system',
                    content=f'端点 {endpoint} 信号量释放失败: {e}'
                )

    def select_endpoint(self, endpoints):
        """
        从多个端点中选择一个
        注意：服务端已具备分布式调度能力，客户端仅需随机选择一个入口
        """
        if not endpoints or not isinstance(endpoints, list):
            return None

        # 随机选择一个入口
        selected = random.choice(endpoints)
        return selected.get('url') or selected.get('endpoint')

    def _build_create_task_payload(self, payload, dim_info, endpoints, api_url, audio_field_names, task_id, test_case_id, api_id):
        """构建创建任务的payload"""
        create_task_payload = payload.copy() if isinstance(payload, dict) else {}

        # 确保包含必需字段
        if "task_type" not in create_task_payload:
            if dim_info and dim_info.get('task_type_code'):
                create_task_payload["task_type"] = dim_info['task_type_code']
            else:
                create_task_payload["task_type"] = "wer"

        # 记录创建任务的 Payload
        self._log(
            level='DEBUG',
            category='execution',
            content=f"创建异步任务 Payload: {str(create_task_payload)}",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )

        # 如果有endpoints且使用api_url，添加endpoints参数用于分布式调度
        # INT-2635：入口 api_url（本请求正打到的服务）不是「远端 worker」——
        # 把它塞进 endpoints 会让 eval_server 自派发给自己并套上固定远程轮询上限，
        # 长耗时 LLM 裁判（reject_judge 单例 ~100s+）被 60s 误杀成
        # "Remote task timeout after 60s"。仅真实 worker 端点才进分布式调度；
        # 过滤后为空则不带 endpoints，由 eval_server 本地执行。
        if endpoints and api_url:
            formatted_endpoints = []
            for endpoint_item in endpoints:
                endpoint_url = get_endpoint_url(endpoint_item)
                if not endpoint_url:
                    continue
                if endpoint_url.rstrip('/') == api_url.rstrip('/'):
                    continue
                formatted_endpoints.append({
                    "endpoint": endpoint_url,
                    "name": endpoint_item.get('name', f"worker-{len(formatted_endpoints) + 1}"),
                    "max_process": get_endpoint_field(endpoint_item, 'max_process', 'maxProcess', 5),
                    "max_timeout": get_endpoint_field(endpoint_item, 'max_timeout', 'maxTimeout', 30)
                })

            if formatted_endpoints:
                create_task_payload["endpoints"] = formatted_endpoints

        return create_task_payload

    def _has_oss_pass_through_value(self, form_fields):
        """检测 form_fields 中是否保留了 oss:// 引用（音频直连对象存储信号）。

        音频 oss:// 引用默认不下载文件化（_extract_files_from_payload 的
        allow_oss_passthrough=True），原值留在 form_fields / rounds 中，由
        eval_server 直连对象存储解析。此时仍须走 multipart 端点 create_task_upload：
        - 复用 eval_server 侧的 rounds 字段提升逻辑（interruption_metrics 等任务类型依赖）；
        - 仅传输文本字段，音频字节不再经隧道上传（大音频 30s 上传超时的根因）。
        """
        return any(isinstance(v, str) and 'oss://' in v for v in form_fields.values())

    def _create_async_task(self, selected_url, form_fields, files, create_task_payload, task_id, test_case_id, api_id, request_timeout=None):
        """调用API创建任务"""
        if files or self._has_oss_pass_through_value(form_fields):
            create_response = self.create_task_upload(
                selected_url, form_fields, files, timeout=request_timeout,
                task_id=task_id, test_case_id=test_case_id)
        else:
            create_response = self.create_task(
                selected_url, create_task_payload, timeout=request_timeout,
                task_id=task_id, test_case_id=test_case_id)
        return create_response

    def _process_async_result(self, create_response, selected_url, task_id, test_case_id, api_id, dim_names=None):
        """处理创建任务后的轮询和结果提取"""
        resp_data = None
        eval_task_id = None
        # 是否已收到明确终态：只有终态才把提交登记标记 terminal（停止时不再取消）；
        # connection/timeout 属于「结果未知」，保留在登记录里供停止时全量取消。
        terminal = False

        try:
            if isinstance(create_response, dict) and create_response.get('code') == 0:
                # INT-2250：data 可能是 null（{"code":0,"data":null}）——判空后再取，
                # 避免 AttributeError 被上层误判为端点故障而换端点重投同一评估
                create_data = create_response.get('data')
                eval_task_id = create_data.get('eval_task_id') if isinstance(create_data, dict) else None
                if eval_task_id:
                    self._log(
                        level='INFO',
                        category='execution',
                        content=f"成功创建异步任务: {eval_task_id}",
                        task_id=task_id,
                        test_case_id=test_case_id,
                        api_id=api_id
                    )

                    # INT-174：登记在途评估任务（方案A 依据——重新评估提交前按
                    # task_id 摘除并取消旧评估）；INT-308：携带 test_case_id
                    # 支持执行中删除用例/任务停止的 case 级取消
                    from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry
                    eval_task_registry.register(eval_task_id, task_id, selected_url,
                                                test_case_id=test_case_id,
                                                dim_key=tuple(dim_names) if dim_names else None)

                    # 2. 等待任务完成
                    result_response = self.wait_for_task_completion(
                        selected_url,
                        eval_task_id,
                        test_case_id=test_case_id,
                        api_id=api_id,
                        task_id=task_id
                    )

                    # INT-174：任务在等待期间被重新评估提交摘除（方案A）——
                    # 结果按取消隔离，不再解释为成功/失败，消费方据此跳过写库
                    if eval_task_registry.is_cancelled(eval_task_id):
                        self._log(
                            level='INFO',
                            category='execution',
                            content=f"异步任务 {eval_task_id} 已被重新评估取消，结果隔离不写库",
                            task_id=task_id,
                            test_case_id=test_case_id,
                            api_id=api_id
                        )
                        # 已主动取消，无需在任务停止时重复取消
                        terminal = True
                        return {'__cancelled__': True, '__error__': '评估任务已被重新评估取消'}

                    if isinstance(result_response, dict):
                        if result_response.get('code') == 0:
                            # 任务成功完成，提取结果数据（INT-2250：data 为 null 时判空）
                            terminal = True
                            result_data = result_response.get('data')
                            resp_data = result_data.get('result', {}) if isinstance(result_data, dict) else {}
                            self._log(
                                level='INFO',
                                category='execution',
                                content=f"异步任务 {eval_task_id} 完成，结果: {str(resp_data)}",
                                task_id=task_id,
                                test_case_id=test_case_id,
                                api_id=api_id
                            )
                            # INT-174：携带 eval_task_id 供消费方（endpoint_worker）
                            # 在真正写库前二次核销取消标记，收窄「核销→落库」之间的
                            # 竞态窗口（旧结果晚到不覆盖新评估结果）
                            if isinstance(resp_data, dict):
                                resp_data['__eval_task_id__'] = eval_task_id
                        else:
                            # 任务失败/等待失败（INT-2250）：优先保留 __error__ 的真实原因
                            # （轮询期端点不可达/超时/状态查询失败文案），并透传错误类别，
                            # 供上层兜底判定与 TRD.error_message 定位——不再塌缩成 "Unknown error"
                            error_msg = (result_response.get('__error__')
                                         or result_response.get('msg')
                                         or f"异步任务执行失败: code={result_response.get('code')}")
                            self._log(
                                level='ERROR',
                                category='execution',
                                content=f"异步任务执行失败: {error_msg}",
                                task_id=task_id,
                                test_case_id=test_case_id,
                                api_id=api_id
                            )
                            resp_data = {'__error__': error_msg}
                            error_kind = result_response.get('__error_kind__')
                            if error_kind:
                                resp_data['__error_kind__'] = error_kind
                            # 业务失败/任务失败算终态；端点不可达/轮询超时属结果未知，
                            # 云端可能仍在计算，保留登记供停止时取消
                            terminal = error_kind not in (
                                EvalErrorKind.CONNECTION.value,
                                EvalErrorKind.TIMEOUT.value,
                            )
                    else:
                        terminal = True
                        resp_data = {'__error__': f"Invalid response format: {str(result_response)}"}
                else:
                    # 创建成功但无 eval_task_id（INT-2250：含 data=null 的协议异常）——
                    # 按业务级失败收敛，不用端点切换重投同一评估
                    error_msg = (f"创建任务失败: 端点 {selected_url} 返回成功但未携带 eval_task_id"
                                 f"（data={'null' if create_data is None else create_data}）")
                    self._log(
                        level='ERROR',
                        category='execution',
                        content=error_msg,
                        task_id=task_id,
                        test_case_id=test_case_id,
                        api_id=api_id
                    )
                    resp_data = {'__error__': error_msg}
            else:
                if isinstance(create_response, dict):
                    # 优先取 __error__（网络异常等场景），其次取 msg，最后兜底
                    error_msg = create_response.get('__error__') or create_response.get('msg', '创建任务失败')
                else:
                    error_msg = str(create_response)
                self._log(
                    level='ERROR',
                    category='execution',
                    content=f"创建异步任务失败: {error_msg}",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )
                resp_data = {'__error__': error_msg}
                # INT-107: 透传错误类别标记（connection/business），供兜底端点降级判定
                if isinstance(create_response, dict) and create_response.get('__error_kind__'):
                    resp_data['__error_kind__'] = create_response['__error_kind__']

            return resp_data
        finally:
            # INT-174：结果消费完毕注销「在途」登记（已被摘除的为 no-op）。
            # 注意 _submissions（按 task_id 的提交登记）不在此删除：
            # 等待超时退出时云端可能仍在跑，停止任务需要它做全量取消（任务 541）。
            if eval_task_id:
                try:
                    from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry
                    if terminal:
                        eval_task_registry.mark_submission_terminal(eval_task_id)
                    eval_task_registry.unregister(eval_task_id)
                except Exception:
                    pass

    def _execute_async_api_flow(self, selected_url, payload, dim_info, endpoints, api_url,
                                task_id, test_case_id, api_id, dim_names, audio_field_names=None,
                                request_timeout=None):
        """
        执行异步任务API流程：创建任务 -> 释放槽位 -> 轮询等待 -> 获取结果

        Returns:
            (resp_data, slot_released) 元组
        """
        # 资源隔离：与 acquire 使用同一 task_type 信号量，避免释放错桶
        task_type = (dim_info or {}).get('task_type_code')

        # 1. 构建创建任务的payload
        create_task_payload = self._build_create_task_payload(
            payload, dim_info, endpoints, api_url, audio_field_names, task_id, test_case_id, api_id
        )

        # 2. 提取文件字段（音频：oss:// 引用直连对象存储，原值透传由 eval_server
        # 解析；presigned URL 经 http 流式下载；http 下载失败为业务级错误，
        # 与评估端点无关）
        try:
            form_fields, files = self._extract_files_from_payload(
                create_task_payload, audio_field_names=audio_field_names,
                allow_oss_passthrough=Config.EVAL_AUDIO_OSS_PASSTHROUGH)
        except AudioAddressResolutionError as e:
            # 早退前必须先释放端点槽位：外层 _acquire_and_execute 对本方法的正常
            # 返回无条件置 slot_released=True（跳过 finally 释放），不补释放会永久
            # 泄漏该端点 1 个 max_process 槽位，反复下载失败将耗尽端点并发。
            # 不得改为上抛——make_api_request_with_fallback 的 except 会捕获并
            # 换端点重投同一 payload，违背「下载失败不换端点、不重复下载」口径
            self.release_endpoint_slot(selected_url, task_type=task_type)
            self._log(
                level='ERROR',
                category='execution',
                content=f"音频地址下载失败，评估终止: {e}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )
            # 消息体（字段 / URL截断 / 原因）已由 AudioAddressResolutionError 携带
            return {'__error__': str(e), '__error_kind__': EvalErrorKind.BUSINESS.value}

        # 3. 调用API创建任务
        create_response = self._create_async_task(
            selected_url, form_fields, files, create_task_payload, task_id, test_case_id, api_id,
            request_timeout=request_timeout,
        )

        # 4. 创建任务后立即释放端点槽位，轮询等待不需要占用并发槽位
        self.release_endpoint_slot(selected_url, task_type=task_type)
        self._log(
            level='DEBUG',
            category='execution',
            content=f"create_task 请求已发送，释放端点 {selected_url} 并发槽位，开始处理响应",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )

        # 5. 处理创建任务后的轮询和结果提取
        resp_data = self._process_async_result(
            create_response, selected_url, task_id, test_case_id, api_id,
            dim_names=dim_names)

        return resp_data

    def _acquire_and_execute(self, selected_url, method, headers, payload, task_id, dim_names, endpoints, api_url, test_case_id, api_id, dim_info, audio_field_names, request_timeout=None):
        """获取端点槽位并执行请求"""
        # 资源隔离：按 task_type 使用独立并发配额
        task_type = (dim_info or {}).get('task_type_code')
        # 尝试获取端点并发槽位，支持排队等待
        self._log(
            level='DEBUG',
            category='execution',
            content=f"尝试获取端点 {selected_url} 的并发槽位 (task_type={task_type or '*'})",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )

        # 使用带超时的acquire_endpoint_slot方法，支持排队等待
        if not self.acquire_endpoint_slot(selected_url, task_type=task_type):
            stack_trace = traceback.format_exc()
            self._log(
                level='ERROR',
                category='execution',
                content=f"端点 {selected_url} 并发数已满，排队超时，无法获取槽位，跳过评估\n堆栈信息: {stack_trace}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )
            return None

        self._log(
            level='DEBUG',
            category='execution',
            content=f"成功获取端点 {selected_url} 的并发槽位",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )

        slot_released = False
        resp_data = None
        try:
            self._log(
                level='INFO',
                category='execution',
                content=f"调用API端点评估: {selected_url} | 维度: {dim_names} | 有效载荷: {str(payload)}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )

            # 所有评测任务都需要使用异步任务
            is_async_api = True

            if is_async_api:
                # 使用异步任务API流程
                self._log(
                    level='INFO',
                    category='execution',
                    content=f"使用异步任务API评估 {dim_names} 维度",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )

                resp_data = self._execute_async_api_flow(
                    selected_url, payload, dim_info, endpoints, api_url,
                    task_id, test_case_id, api_id, dim_names,
                    audio_field_names=audio_field_names,
                    request_timeout=request_timeout,
                )
                slot_released = True
            else:
                # 使用传统同步API
                resp_data = self.make_api_request(selected_url, method, headers, payload)

            self._log(
                level='INFO',
                category='execution',
                content=f"端点 {selected_url} 请求完成，响应：{str(resp_data)}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )
        finally:
            # 释放端点并发槽位（如果尚未释放）
            if not slot_released:
                self.release_endpoint_slot(selected_url, task_type=task_type)
                self._log(
                    level='DEBUG',
                    category='execution',
                    content=f"释放端点 {selected_url} 并发槽位 (task_type={task_type or '*'})",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )
        return resp_data

    def make_api_request_with_fallback(self, endpoints, method, headers, payload, task_id, dim_names, api_url=None, test_case_id=None, api_id=None, dim_info=None, audio_field_names=None, api_settings=None):
        """
        发起API请求，支持失败时切换到备用端点
        同时支持同步API和异步任务API（WER/SER计算器服务）

        INT-107 降级路径：主端点连接级失败（不可达）时，按配置
        evaluation_service.eval_fallback_urls 依次尝试兜底评估端点；
        业务级失败（HTTP 4xx/5xx、任务执行失败）不切换，避免重复计分。

        Args:
            endpoints: API端点列表
            method: 请求方法
            headers: 请求头
            payload: 请求体
            task_id: 应用任务ID
            dim_names: 维度名称列表
            api_url: Master节点入口URL（分布式架构）
            test_case_id: 用例ID
            api_id: API ID
            dim_info: 维度详细信息字典，包含 dimension_type, task_type_code 等
            api_settings: 维度 API 配置；INT-2287：其 timeout（毫秒）用作创建任务的出站超时
        """
        # 选择URL：优先使用api_url，否则从endpoints中选择
        selected_url = api_url if api_url else self.select_endpoint(endpoints)
        if not selected_url:
            return None, None

        # INT-2287：维度配置的出站超时（api_settings.timeout，毫秒）在整条请求链上生效
        request_timeout = get_api_timeout_seconds(api_settings)
        resp_data = None

        try:
            resp_data = self._acquire_and_execute(
                selected_url, method, headers, payload, task_id, dim_names,
                endpoints, api_url, test_case_id, api_id, dim_info, audio_field_names,
                request_timeout=request_timeout,
            )
            if resp_data is None:
                return None, None
        except Exception as e:
            self._log(
                level='WARNING',
                category='execution',
                content=f"端点 {selected_url} 返回错误: {str(e)}，尝试其他端点",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )

            # 只有当没有使用api_url时，才尝试其他端点
            if not api_url:
                selected_url, resp_data = self._try_fallback_endpoints(
                    endpoints, selected_url, method, headers, payload,
                    task_id, test_case_id, api_id, dim_names, dim_info,
                    audio_field_names=audio_field_names,
                    request_timeout=request_timeout,
                )

        # INT-107: 主端点连接级失败时，按配置尝试兜底评估端点
        if self._is_connection_error(resp_data):
            fb_selected_url, fb_resp_data = self._try_configured_fallback_urls(
                selected_url, endpoints, method, headers, payload, task_id,
                test_case_id, api_id, dim_names, dim_info, audio_field_names,
                primary_error=resp_data,
                request_timeout=request_timeout,
            )
            if fb_resp_data is not None:
                return fb_selected_url, fb_resp_data

        return selected_url, resp_data

    @staticmethod
    def _is_connection_error(resp_data):
        """响应是否为连接级失败（端点不可达，评估任务未被接受）"""
        return (isinstance(resp_data, dict)
                and resp_data.get('__error_kind__') == EvalErrorKind.CONNECTION.value)

    @staticmethod
    def _get_fallback_urls(exclude_url=None):
        """读取配置的兜底评估端点列表（默认空 = 不降级）

        优先级：系统设置（评估服务）> 环境变量 EVAL_FALLBACK_URLS（逗号分隔）>
        shared/config/concurrency_config.json 的 evaluation_service.eval_fallback_urls（列表）。
        """
        urls = []
        try:
            from shared.infrastructure.eval_config_client import (
                KEY_RELAY_FALLBACK_URLS,
                eval_config_client,
            )
            override = eval_config_client.option(KEY_RELAY_FALLBACK_URLS)
            if isinstance(override, list):
                urls = [str(u).strip() for u in override]
        except Exception:
            urls = []
        raw = os.environ.get('EVAL_FALLBACK_URLS', '')
        if not urls and raw.strip():
            urls = [u.strip() for u in raw.split(',')]
        if not urls:
            cfg = config_manager.get_value('evaluation_service', 'eval_fallback_urls', [])
            urls = [str(u).strip() for u in cfg] if isinstance(cfg, (list, tuple)) else (
                [u.strip() for u in str(cfg).split(',')] if str(cfg).strip() else [])
        return [u for u in urls if u and u != exclude_url]

    def _try_configured_fallback_urls(self, selected_url, endpoints, method, headers, payload,
                                       task_id, test_case_id, api_id, dim_names, dim_info,
                                       audio_field_names, primary_error, request_timeout=None):
        """按配置依次尝试兜底评估端点

        Returns:
            (selected_url, resp_data) 元组：兜底成功时指向兜底端点与其结果；
            全部失败时返回 (主端点, None)（调用方保留主端点错误继续原流程）
        """
        fallback_urls = self._get_fallback_urls(exclude_url=selected_url)
        if not fallback_urls:
            return selected_url, None

        self._log(
            level='WARNING',
            category='execution',
            content=f"评估端点 {selected_url} 连接失败（{primary_error.get('__error__', '')}），"
                    f"尝试兜底端点: {fallback_urls}",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )

        for fallback_url in fallback_urls:
            # INT-2250 重投判重：同一 (task_id, test_case_id, 维度组) 已在该兜底端点有
            # 在途评估时跳过，避免重复提交同一评估（重复计分/重复占端点并发）
            from evaluation_service.infrastructure.evaluation_api.api_request_handler import eval_task_registry
            dim_key = tuple(dim_names) if dim_names else None
            if eval_task_registry.has_inflight(task_id, test_case_id, fallback_url, dim_key):
                self._log(
                    level='WARNING',
                    category='execution',
                    content=f"兜底端点 {fallback_url} 已有同一评估在途"
                            f"（task_id={task_id}, test_case_id={test_case_id}, 维度={dim_names}），跳过重投",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )
                continue

            should_break, new_selected_url, fb_resp = self._try_single_fallback(
                fallback_url, endpoints, method, headers, payload,
                task_id, test_case_id, api_id, dim_names, dim_info,
                audio_field_names=audio_field_names,
                request_timeout=request_timeout,
            )
            if should_break and isinstance(fb_resp, dict) and '__error__' not in fb_resp:
                self._log(
                    level='INFO',
                    category='execution',
                    content=f"兜底端点 {fallback_url} 评估成功，替代主端点 {selected_url}",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )
                return new_selected_url or fallback_url, fb_resp

        self._log(
            level='ERROR',
            category='execution',
            content=f"评估端点 {selected_url} 与全部兜底端点均不可达，维度评估失败",
            task_id=task_id,
            test_case_id=test_case_id,
            api_id=api_id
        )
        return selected_url, None

    def _try_single_fallback(self, fallback_url, endpoints, method, headers, payload,
                              task_id, test_case_id, api_id, dim_names, dim_info, audio_field_names=None,
                              request_timeout=None):
        """单个备用端点的尝试逻辑

        Returns:
            (should_break, new_selected_url, resp_data) 元组
        """
        # 跳过无效备用端点
        if not fallback_url or not fallback_url.startswith(('http://', 'https://')):
            self._log(
                level='WARNING',
                category='execution',
                content=f"跳过无效备用端点: {fallback_url}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )
            return False, None, None

        # 资源隔离：兜底端点同样按 task_type 使用独立配额
        task_type = (dim_info or {}).get('task_type_code')

        try:
            # 尝试获取备用端点的并发槽位，支持排队等待
            self._log(
                level='DEBUG',
                category='execution',
                content=f"尝试获取备用端点 {fallback_url} 的并发槽位",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )

            if not self.acquire_endpoint_slot(fallback_url, task_type=task_type):
                self._log(
                    level='WARNING',
                    category='execution',
                    content=f"备用端点 {fallback_url} 并发数已满，排队超时，跳过该端点",
                    task_id=task_id,
                    test_case_id=test_case_id,
                    api_id=api_id
                )
                return False, None, None

            self._log(
                level='DEBUG',
                category='execution',
                content=f"成功获取备用端点 {fallback_url} 的并发槽位",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )

            fallback_slot_released = False
            resp_data = None
            try:
                # 所有评测任务都需要使用异步任务
                is_async_api = True

                if is_async_api:
                    resp_data = self._execute_async_api_flow(
                        fallback_url, payload, dim_info, endpoints, None,
                        task_id, test_case_id, api_id, dim_names,
                        audio_field_names=audio_field_names,
                        request_timeout=request_timeout,
                    )
                    fallback_slot_released = True

                    if resp_data and '__error__' not in resp_data:
                        self._log(
                            level='INFO',
                            content=f"切换到备用端点 {fallback_url} 成功，异步任务完成",
                            task_id=task_id,
                            test_case_id=test_case_id,
                            api_id=api_id
                        )
                        return True, fallback_url, resp_data
                    else:
                        error_msg = resp_data.get('__error__', 'Unknown error') if isinstance(resp_data, dict) else 'Unknown error'
                        self._log(
                            level='WARNING',
                            content=f"备用端点 {fallback_url} 异步任务失败: {error_msg}",
                            task_id=task_id,
                            test_case_id=test_case_id,
                            api_id=api_id
                        )
                        return False, None, resp_data
                else:
                    # 使用传统同步API
                    resp_data = self.make_api_request(fallback_url, method, headers, payload)
                    self._log(
                        level='INFO',
                        content=f"切换到备用端点 {fallback_url} 成功",
                        task_id=task_id,
                        test_case_id=test_case_id,
                        api_id=api_id
                    )
                    return True, fallback_url, resp_data
            finally:
                if not fallback_slot_released:
                    self.release_endpoint_slot(fallback_url, task_type=task_type)
        except Exception as fallback_e:
            self._log(
                level='WARNING',
                content=f"备用端点 {fallback_url} 调用失败: {str(fallback_e)}",
                task_id=task_id,
                test_case_id=test_case_id,
                api_id=api_id
            )
            return False, None, None

    def _try_fallback_endpoints(self, endpoints, selected_url, method, headers, payload,
                                 task_id, test_case_id, api_id, dim_names, dim_info, audio_field_names=None,
                                 request_timeout=None):
        """
        尝试备用端点

        Returns:
            (selected_url, resp_data) 元组
        """
        resp_data = None

        for i, endpoint_item in enumerate(endpoints):
            fallback_url = get_endpoint_url(endpoint_item)
            if fallback_url == selected_url:
                continue

            should_break, new_selected_url, current_resp = self._try_single_fallback(
                fallback_url, endpoints, method, headers, payload,
                task_id, test_case_id, api_id, dim_names, dim_info, audio_field_names,
                request_timeout=request_timeout,
            )
            if should_break or current_resp is not None:
                resp_data = current_resp
            if should_break:
                selected_url = new_selected_url
                break

        return selected_url, resp_data
