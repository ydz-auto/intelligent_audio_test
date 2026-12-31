# -*- coding: utf-8 -*-
"""Perf：任务列表读模型查询往返收敛单测。

锁定本轮只读接口性能优化（2026-12-31）：
- 合并容器统计（total=whole∪picked / whole / picked）由 3 次 count 收敛为
  1 次 UNION ALL 聚合，且重叠容器只计一次；
- 列表 total 与分页行合并为一条 SQL（标量子查询），空页回退单独 count；
- device_types 复用页级 TaskCase 聚合列 + 设备/API 关系存在集合派生
  （不再额外发 fetch_task_device_types 查询），用例级优先、关系回退口径不变。

DB：进程级 SQLite（tests/conftest.py 注入），按需 create_all，用例前后清理。
"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

from shared.models.database import (
    Base, init_db, get_engine, get_db_session, remove_db_session,
)

_TABLES = None


def _ensure_tables():
    global _TABLES
    if _TABLES is None:
        init_db(pool_size=2)
        from task_service.infrastructure.persistence.models import (
            Task, TaskCase, TaskDevice, TaskAPI, TaskMergeRelation,
            TaskCherryPickRelation, TaskLaboratoryRelation, Favorite,
            Tag, TaskTag,
        )
        _TABLES = [t.__table__ for t in (
            Task, TaskCase, TaskDevice, TaskAPI, TaskMergeRelation,
            TaskCherryPickRelation, TaskLaboratoryRelation, Favorite,
            Tag, TaskTag,
        )]
        Base.metadata.create_all(bind=get_engine(), tables=_TABLES)
    return _TABLES


def _cleanup():
    session = get_db_session()
    try:
        for table in reversed(_TABLES):
            session.execute(table.delete())
        session.commit()
    finally:
        remove_db_session()


@pytest.fixture()
def db():
    tables = _ensure_tables()
    _cleanup()
    yield tables
    _cleanup()


def _patch_report_batch(monkeypatch):
    from task_service.infrastructure.acl.report_acl_repository import (
        report_acl_repository,
    )
    monkeypatch.setattr(
        report_acl_repository, 'list_reports_by_task_ids',
        lambda task_ids: {})


def _add_task(session, name, **kwargs):
    from task_service.infrastructure.persistence.models import Task
    base = datetime(2026, 1, 1, 10, 0, 0)
    task = Task(
        name=name,
        status=kwargs.pop('status', 'completed'),
        total_cases=kwargs.pop('total_cases', 0),
        created_at=kwargs.pop('created_at', base),
        **kwargs,
    )
    session.add(task)
    session.flush()
    return task


def test_container_stats_single_union_query_and_overlap(db, monkeypatch):
    from task_service.infrastructure.persistence.models import (
        Task, TaskMergeRelation, TaskCherryPickRelation,
    )
    from task_service.infrastructure.read_models.task_read_model import TaskReadModel

    _patch_report_batch(monkeypatch)
    session = get_db_session()
    try:
        a = _add_task(session, 'A')
        b = _add_task(session, 'B')
        both = _add_task(session, 'D-both')
        deleted = _add_task(session, 'E-deleted', deleted=True)
        session.add_all([
            TaskMergeRelation(merged_task_id=a.id, source_task_id=1,
                              source_result_count=5),
            TaskMergeRelation(merged_task_id=both.id, source_task_id=2,
                              source_result_count=3),
            TaskCherryPickRelation(cherry_pick_task_id=b.id, source_task_id=3,
                                   result_id=10),
            TaskCherryPickRelation(cherry_pick_task_id=both.id, source_task_id=4,
                                   result_id=11),
            TaskMergeRelation(merged_task_id=deleted.id, source_task_id=5,
                              source_result_count=1),
        ])
        session.commit()
    finally:
        remove_db_session()

    statements = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, 'before_cursor_execute', _capture)
    try:
        result = TaskReadModel().search_tasks(page=1, per_page=10)
    finally:
        event.remove(engine, 'before_cursor_execute', _capture)

    # 并集 total=3（A/B/D）、whole=2（A/D）、picked=2（B/D），重叠容器只计一次
    assert result['stats'] == {'total': 3, 'whole': 2, 'picked': 2}
    # 容器统计收敛为 1 条 UNION ALL 聚合 SQL（原为 3 次独立 count）
    union_stmts = [s for s in statements if 'UNION ALL' in s.upper()]
    assert len(union_stmts) == 1, union_stmts

    deleted_res = TaskReadModel().search_tasks(page=1, per_page=10, deleted=True)
    assert deleted_res['stats'] == {'total': 1, 'whole': 1, 'picked': 0}


def test_device_types_derived_from_case_rows_and_relation_fallback(db, monkeypatch):
    from task_service.infrastructure.acl.device_acl_repository import (
        device_acl_repository,
    )
    from task_service.infrastructure.acl.report_acl_repository import (
        api_test_acl_repository,
    )
    from task_service.infrastructure.persistence.models import (
        TaskCase, TaskDevice, TaskAPI,
    )
    from task_service.infrastructure.read_models.task_read_model import TaskReadModel

    _patch_report_batch(monkeypatch)
    # 单元测试 SQLite 未建共享库 devices/apis 表：直接给投影替身（失败回滚会
    # expire 已加载的 ORM 对象）；本用例只验证 device_types 派生口径。
    monkeypatch.setattr(device_acl_repository, 'get_device_statuses',
                        lambda ids: [])
    monkeypatch.setattr(api_test_acl_repository, 'fetch_api_list',
                        lambda ids: [])
    session = get_db_session()
    try:
        case_types = _add_task(session, 'case-types')
        dev_fallback = _add_task(session, 'dev-fallback')
        api_fallback = _add_task(session, 'api-fallback')
        mixed_fallback = _add_task(session, 'mixed-fallback')
        blank_case = _add_task(session, 'blank-case')
        reverse_case = _add_task(session, 'reverse-case')

        session.add_all([
            # 用例级 device_type 优先（多路由去重）
            TaskCase(task_id=case_types.id, test_case_id='tc1',
                     execution_status='completed', evaluation_status='completed',
                     device_type='http_api', device_id='1'),
            TaskCase(task_id=case_types.id, test_case_id='tc2',
                     execution_status='completed', evaluation_status='completed',
                     device_type='physical', device_id='1'),
            TaskCase(task_id=case_types.id, test_case_id='tc3',
                     execution_status='completed', evaluation_status='completed',
                     device_type='http_api', device_id='2'),
            # 用例级为空串 → 回退任务级关系
            TaskCase(task_id=blank_case.id, test_case_id='tc4',
                     execution_status='completed', evaluation_status='completed',
                     device_type='', device_id=None),
            TaskDevice(task_id=blank_case.id, device_id=1),
            TaskDevice(task_id=dev_fallback.id, device_id=1),
            TaskAPI(task_id=api_fallback.id, api_id=1),
            TaskDevice(task_id=mixed_fallback.id, device_id=1),
            TaskAPI(task_id=mixed_fallback.id, api_id=1),
            # 逆序插入：输出仍按 device_type 字符串固定排序（不随 GROUP BY 行序）
            TaskCase(task_id=reverse_case.id, test_case_id='tc5',
                     execution_status='completed', evaluation_status='completed',
                     device_type='physical', device_id='1'),
            TaskCase(task_id=reverse_case.id, test_case_id='tc6',
                     execution_status='completed', evaluation_status='completed',
                     device_type='http_api', device_id='2'),
        ])
        session.commit()
        ids = {
            'case_types': case_types.id,
            'blank_case': blank_case.id,
            'dev_fallback': dev_fallback.id,
            'api_fallback': api_fallback.id,
            'mixed_fallback': mixed_fallback.id,
            'reverse_case': reverse_case.id,
        }
    finally:
        remove_db_session()

    result = TaskReadModel().search_tasks(page=1, per_page=10)
    by_id = {item['id']: item for item in result['items']}
    assert by_id[ids['case_types']]['device_types'] == ['http_api', 'physical']
    assert by_id[ids['blank_case']]['device_types'] == ['physical']
    assert by_id[ids['dev_fallback']]['device_types'] == ['physical']
    assert by_id[ids['api_fallback']]['device_types'] == ['http_api']
    assert by_id[ids['mixed_fallback']]['device_types'] == ['http_api', 'physical']
    assert by_id[ids['reverse_case']]['device_types'] == ['http_api', 'physical']


def test_page_count_merged_and_empty_page_falls_back_to_count(db, monkeypatch):
    from task_service.infrastructure.read_models.task_read_model import TaskReadModel

    _patch_report_batch(monkeypatch)
    base = datetime(2026, 1, 1, 10, 0, 0)
    session = get_db_session()
    try:
        session.add_all([
            _add_task(session, f'T{i}', created_at=base + timedelta(minutes=i))
            for i in range(25)
        ])
        session.commit()
    finally:
        remove_db_session()

    model = TaskReadModel()
    page1 = model.search_tasks(page=1, per_page=10)
    assert page1['total'] == 25 and page1['pages'] == 3
    assert len(page1['items']) == 10
    page3 = model.search_tasks(page=3, per_page=10)
    assert page3['total'] == 25 and len(page3['items']) == 5
    # 超出页码：空页回退单独 count，total/pages 仍正确
    page4 = model.search_tasks(page=4, per_page=10)
    assert page4['total'] == 25 and page4['pages'] == 3
    assert page4['items'] == []
