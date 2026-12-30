# -*- coding: utf-8 -*-
"""
task_service gRPC server 启动模块。

端口：51061
注册 servicer：
- ExecutionService
- TaskConfigService
- TestCaseConfigService
- TagConfigService
- AlgorithmConfigService
- TaskDataService（P1.5 新增，跨服务数据查询）

注：EvaluationConfigService 已迁移至 evaluation_service。
"""

import logging
import os
from concurrent import futures

import grpc

from shared.proto import task_service_pb2_grpc as task_grpc
from shared.infrastructure.config import BaseConfig
from shared.infrastructure.grpc_interceptors import (
    server_db_scope_interceptor, server_log_interceptor, server_user_context_interceptor,
)
from shared.utils.config_manager import config_manager
from shared.config.service_ports import TASK_SERVICE_GRPC_PORT
from task_service.interfaces.grpc import (
    ExecutionServiceServicer,
    TaskConfigServiceServicer,
    PublishedTaskConfigServiceServicer,
    TestCaseConfigServiceServicer,
    TagConfigServiceServicer,
    AlgorithmConfigServiceServicer,
    TaskDataServiceServicer,
    DataTransferServiceServicer,
    CherryPickServiceServicer,
    ReviewServiceServicer,
    EvaluationStrategyServiceServicer,
)

logger = logging.getLogger(__name__)


def start_grpc_server(port=TASK_SERVICE_GRPC_PORT):
    """启动 task_service 的 gRPC server

    Args:
        port: gRPC 监听端口，默认 51061

    Returns:
        grpc.Server: 已启动的 server 实例，调用方持有引用以防被 GC 回收
    """
    # gRPC 线程池大小配置化：环境变量 TASK_SERVICE_GRPC_WORKERS 优先，
    # 其次 concurrency_config.json 的 grpc.task_service_workers（缺省 32）。
    # 10 并发线程在列表/详情链路同时混跑时队列化严重（20 并发 /tasks 雪崩），
    # 16~32 个阻塞式工作线程配合单请求耗时收敛可维持吞吐。
    # 与 DB 连接池联动：池缺省 pool_size=20 + max_overflow=5（上限 25 条，
    # 见 task_service/app.py 与 shared/models/database.py），workers(32) 略高于
    # DB 池上限时短暂 DB 等待由池排队兜底；如需显著提高并发，请同时调大
    # TASK_SERVICE_DB_POOL_SIZE（以及 PostgreSQL max_connections 预算），避免
    # workers 远大于 DB 池导致线程空等。
    _env_workers = (os.environ.get('TASK_SERVICE_GRPC_WORKERS') or '').strip()
    try:
        _max_workers = int(_env_workers) if _env_workers else int(
            config_manager.get_value('grpc', 'task_service_workers', 32) or 32)
    except (TypeError, ValueError):
        _max_workers = 32
    _max_workers = max(1, _max_workers)
    # grpcio 默认收发上限 4MiB，恰为聚合查询响应上限（INT-1224：用例标签视图
    # view=tag perPage=50 真实库实测 4.07MiB → RESOURCE_EXHAUSTED），显式放大；
    # 客户端 channel 侧需同步设置（shared/clients/_grpc_channels.py）。
    _max_message_bytes = BaseConfig.GRPC_MAX_MESSAGE_MB * 1024 * 1024
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=_max_workers),
        options=[
            ('grpc.max_receive_message_length', _max_message_bytes),
            ('grpc.max_send_message_length', _max_message_bytes),
        ],
        interceptors=[server_db_scope_interceptor, server_log_interceptor,
                      server_user_context_interceptor],
    )
    task_grpc.add_ExecutionServiceServicer_to_server(ExecutionServiceServicer(), server)
    task_grpc.add_TaskConfigServiceServicer_to_server(TaskConfigServiceServicer(), server)
    task_grpc.add_PublishedTaskConfigServiceServicer_to_server(PublishedTaskConfigServiceServicer(), server)
    task_grpc.add_TestCaseConfigServiceServicer_to_server(TestCaseConfigServiceServicer(), server)
    task_grpc.add_TagConfigServiceServicer_to_server(TagConfigServiceServicer(), server)
    task_grpc.add_AlgorithmConfigServiceServicer_to_server(AlgorithmConfigServiceServicer(), server)
    task_grpc.add_TaskDataServiceServicer_to_server(TaskDataServiceServicer(), server)
    task_grpc.add_DataTransferServiceServicer_to_server(DataTransferServiceServicer(), server)
    task_grpc.add_CherryPickServiceServicer_to_server(CherryPickServiceServicer(), server)
    task_grpc.add_ReviewServiceServicer_to_server(ReviewServiceServicer(), server)
    task_grpc.add_EvaluationStrategyServiceServicer_to_server(EvaluationStrategyServiceServicer(), server)
    server.add_insecure_port(f'[::]:{port}')
    server.start()
    logger.info("task_service gRPC server started on port %s (workers=%s)", port, _max_workers)
    return server


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    _server = start_grpc_server()
    try:
        _server.wait_for_termination()
    except KeyboardInterrupt:
        _server.stop(0)
