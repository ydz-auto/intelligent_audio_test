# -*- coding: utf-8 -*-
"""FastAPI application factory for task_service.

职责：任务调度、分发、进度管理、结果汇总、评估计算。
保留原有的 gRPC server 启动、调度器、评估服务、Redis 注册等初始化逻辑，
仅将原 http.server HTTP 入口替换为 FastAPI + uvicorn。
"""

import os
import sys
import logging
from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)

current_dir = os.path.dirname(os.path.abspath(__file__))
project_dir = os.path.dirname(current_dir)
sys.path.insert(0, project_dir)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(project_dir, '.env'))
except ImportError:
    logger.debug("python-dotenv 未安装，跳过 .env 加载", exc_info=True)

from fastapi import FastAPI

from shared.models.database import init_db
from shared.utils.service_registry import RedisServiceRegistry
from task_service.config.config import Config

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(name)s: %(message)s'
)

# 将 DatabaseLogHandler 挂到 root logger，使标准 logging.getLogger() 调用也走分流逻辑
from shared.utils.log_handler import get_db_handler
logging.getLogger().addHandler(get_db_handler())

# 全局引用，防止 GC（gRPC server 需要在 lifespan 之外保持引用）
_grpc_server = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时初始化 DB / 调度器 / 评估服务 / 服务注册 / gRPC server，关闭时清理。"""
    global _grpc_server

    Config.validate()
    # DB 连接池：TASK_SERVICE_DB_POOL_SIZE 可调（缺省 20，QueuePool 另含
    # max_overflow=5，上限 25）。与 gRPC workers（TASK_SERVICE_GRPC_WORKERS，
    # 缺省 32）联动：提高 workers 时请同步评估连接池与 PostgreSQL
    # max_connections 预算，避免线程大量排队等连接。
    try:
        _pool_size = max(1, int(os.environ.get('TASK_SERVICE_DB_POOL_SIZE', '20') or 20))
    except (TypeError, ValueError):
        _pool_size = 20
    init_db(pool_size=_pool_size)
    logger.info("数据库连接池已初始化 (pool_size=%s)", _pool_size)

    # 服务注册（提前）：生成本实例标识 instance_id，后续启动恢复 / 调度器
    # 按实例归属过滤（多实例下实例 B 重启不误杀实例 A 正在运行的任务）
    registry = RedisServiceRegistry()
    instance_id = registry.register('task_service', Config.SERVICE_HOST, Config.PORT)

    # 将本实例标识注入执行引擎，供调度器兜底拉取 / 队列消费做归属校验
    from task_service.core.execution_engine import execution_engine
    execution_engine.instance_id = instance_id

    # 启动恢复：将上次停机遗留的中间态任务/用例/结果标记为 failed，
    # 必须在调度器启动之前执行；只处理归属本实例或未归属的任务
    #（PENDING 任务保留，由 DB 兜底调度自动拉起；他实例名下任务不动）
    from task_service.infrastructure.persistence.task_repository import task_repository
    try:
        recovered = task_repository.mark_interrupted_tasks_failed(instance_id=instance_id)
        logger.info("服务重启状态恢复完成: %s", recovered)
    except Exception as e:
        logger.warning("服务重启状态恢复失败（不阻塞启动）: %s", e)

    # 参考参数异步刷新任务恢复（INT-76）：收养归属已下线实例的孤儿任务并重放，
    # 必须在本实例注册之后执行（依赖心跳存活判定）
    try:
        from task_service.application.testcase.reference_refresh_task import (
            recover_orphan_reference_refresh_tasks,
        )
        adopted = recover_orphan_reference_refresh_tasks(instance_id=instance_id)
        if adopted:
            logger.info("参考参数刷新孤儿任务恢复完成: %s 个", adopted)
    except Exception as e:
        logger.warning("参考参数刷新孤儿任务恢复失败（不阻塞启动）: %s", e)

    # 清理孤儿任务控制标志（task:stop: / task:pause:）
    # 多实例下保留仍在运行/暂停任务（含其它存活实例名下）的标志，
    # 其余残留标志一并清除，避免冷启动后残留信号影响后续同名任务。
    try:
        from shared.models.database import get_db_session
        from task_service.infrastructure.persistence.models import Task
        from shared.utils.status_constants import TaskStatus as SharedTaskStatus
        from shared.utils import distributed_coordinator as _dc
        session = get_db_session()
        try:
            active_rows = session.query(Task.id).filter(
                Task.deleted == False,  # noqa: E712
                Task.status.in_([
                    SharedTaskStatus.RUNNING,
                    SharedTaskStatus.PAUSED,
                    SharedTaskStatus.EVALUATING,
                    SharedTaskStatus.REEVALUATING,
                ]),
            ).all()
            active_ids = [row[0] for row in active_rows]
        finally:
            session.close()
        cleaned = _dc.cleanup_orphan_task_control_flags(active_ids)
        if cleaned:
            logger.info("清理孤儿任务控制标志完成: %s 个", cleaned)
    except Exception as e:
        logger.warning("清理孤儿任务控制标志失败（不阻塞启动）: %s", e)

    # 初始化任务调度器
    execution_engine._init_scheduler()
    execution_engine.start_event_subscribers()
    logger.info("任务调度器初始化完成")

    # 注：评估服务已迁移至 evaluation_service 微服务，通过 gRPC 调用
    logger.info("评估服务已迁移至 evaluation_service（gRPC 调用）")

    # 启动 gRPC server
    from task_service.interfaces.grpc.server import start_grpc_server
    try:
        _grpc_server = start_grpc_server(port=Config.GRPC_PORT)
        logger.info("gRPC server started on port %s", Config.GRPC_PORT)
    except Exception as e:
        logger.warning("gRPC server failed to start: %s", e)

    # 启动软删除硬清理守护线程（60天后物理删除逻辑删除记录，只清理本服务 owned 表）
    from task_service.infrastructure.persistence.soft_delete_cleaner import get_cleaner as get_soft_delete_cleaner
    _soft_delete_cleaner = get_soft_delete_cleaner()
    _soft_delete_cleaner.start()

    # 启动 logs 表保留清扫守护线程（INT-1785）：每日按 LOG_DB_RETENTION_DAYS
    # 归档并删除过期行，审计类（auth/device/benchmark）不参与；单日失败不阻断服务
    from task_service.infrastructure.persistence.log_retention_cleaner import (
        get_retention_cleaner,
    )
    _log_retention_cleaner = get_retention_cleaner()
    _log_retention_cleaner.start()

    logger.info("task_service FastAPI app started")
    yield

    # 停止日志保留清扫线程
    _log_retention_cleaner.stop()

    # 停止软删除清理线程
    _soft_delete_cleaner.stop()

    # 关闭 gRPC server
    if _grpc_server is not None:
        try:
            _grpc_server.stop(0)
            logger.info("gRPC server stopped")
        except Exception as e:
            logger.warning("gRPC server stop error: %s", e)

    logger.info("task_service shutting down")


def create_app(config_name='default') -> FastAPI:
    """Create and configure the FastAPI application for task_service."""
    app = FastAPI(
        title="Intelligent Audio Test - Task Service",
        lifespan=lifespan,
    )

    @app.get('/health')
    def health():
        return {
            'status': 'ok',
            'service': 'task_service',
        }

    # 挂载管理路由
    from task_service.interfaces.api.admin import setup_admin_routes
    setup_admin_routes(app)

    return app


app = create_app()


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(
        "task_service.app:app",
        host="0.0.0.0",
        port=Config.PORT,
        workers=1,
        log_level="info",
    )
