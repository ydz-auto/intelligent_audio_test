# -*- coding: utf-8 -*-
"""tests/unit 测试隔离夹具（INT-81 验收补充）。

真实日志链（ReevaluationExecutor._log、审计写入等）会经 get_db_handler()
惰性创建进程级全局 DatabaseLogHandler，其后台 worker 与队列条目会跨测试
文件存活：后续测试运行期间继续发 TASK_LOG 事件 / 调用（可能已被替换的）
batch_create_logs，污染 INT-65 restore 事件计数断言与 audit emit captured
断言（全量回归中同类失败在两个用例间游走的根因）。

本夹具在每个测试结束后清空积压并停掉 worker，重置全局引用；后续测试
经 get_db_handler() 惰性重建干净实例。
"""
import queue

import pytest


@pytest.fixture
def isolated_sqlite_db(tmp_path):
    """每用例独立 SQLite 文件库：替换全局 engine/SessionFactory 并在用例后完整恢复。

    修复共享进程级 sqlite 下「上一个用例遗留 scoped_session / 全局 engine 泄漏 →
    单文件绿、全量并行 no such table」的隔离问题：
    - 文件建在 tmp_path（绝不写仓库工作目录）；
    - 配置新 engine 前先 remove_db_session，避免命中旧 engine 绑定的残留会话；
    - teardown 恢复原 _engine 与 SessionFactory.bind，不污染同 worker 后续用例。
    """
    import shared.models.database as database
    from sqlalchemy import create_engine

    old_engine = getattr(database, '_engine', None)
    old_bind = None
    try:
        old_bind = database._SessionFactory.kw.get('bind')
    except Exception:
        pass
    database.remove_db_session()
    # 预导入全部服务的 PO 包，保证 create_all 建齐表（不依赖用例文件内延迟 import）
    import importlib
    for _pkg in (
        'task_service.infrastructure.persistence.models',
        'report_service.infrastructure.persistence.models',
        'api_test_service.infrastructure.persistence.models',
        'evaluation_service.infrastructure.persistence.models',
        'algorithm_service.infrastructure.persistence.models',
        'audio_service.infrastructure.persistence.models',
        'device_service.infrastructure.persistence.models',
        'auth_service.infrastructure.persistence.models',
        'agent_service.infrastructure.persistence.models',
        'analysis_service.infrastructure.persistence.models',
        'e2e_test_service.infrastructure.persistence.models',
    ):
        try:
            importlib.import_module(_pkg)
        except ImportError:
            pass
    engine = create_engine(
        f'sqlite:///{tmp_path / "isolated_unit.db"}',
        connect_args={'check_same_thread': False})
    database._engine = engine
    database._SessionFactory.configure(bind=engine)
    database.Base.metadata.create_all(engine)
    try:
        yield database
    finally:
        try:
            database.remove_db_session()
        finally:
            engine.dispose()
            database._engine = old_engine
            try:
                database._SessionFactory.configure(bind=old_bind)
            except Exception:
                pass


@pytest.fixture(autouse=True)
def _quiesce_global_log_worker():
    yield

    import shared.utils.log_handler._state as lh_state

    prev = lh_state._global_db_handler
    if prev is not None:
        try:
            # 先清空积压条目再发退出哨兵：worker 对 DB 路径批写失败有 1s 退避，
            # 依赖 worker 自行清空会超时遗留活线程
            while True:
                try:
                    prev.queue.get_nowait()
                except queue.Empty:
                    break
            prev.queue.put(None)
            worker = getattr(prev, 'worker_thread', None)
            if worker is not None:
                worker.join(timeout=1.0)
        except Exception:
            pass
        lh_state._global_db_handler = None
