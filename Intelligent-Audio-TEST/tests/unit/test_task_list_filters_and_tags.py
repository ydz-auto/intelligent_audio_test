# -*- coding: utf-8 -*-
"""任务列表筛选与标签：标签（AND）/ 被测设备 / 被测用例 / 描述与标签搜索 / 全局收藏 / 任务标签写接口。

DB：进程级 SQLite（tests/conftest.py 注入），按需 create_all，用例前后清理本文件用到的表。
"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from datetime import datetime

import pytest

from shared.models.database import (
    Base, init_db, get_engine, get_db_session, remove_db_session,
)
from shared.infrastructure.user_context import (
    set_current_user_id, set_current_user_permissions,
)


_TABLES = None


def _ensure_tables():
    global _TABLES
    if _TABLES is None:
        init_db(pool_size=2)
        from task_service.infrastructure.persistence.models import (
            Task, TaskCase, TaskDevice, TaskAPI, TaskTag, Tag, Favorite,
            TaskLaboratoryRelation, TaskMergeRelation, TaskCherryPickRelation,
        )
        _TABLES = [t.__table__ for t in (
            Task, TaskCase, TaskDevice, TaskAPI, TaskTag, Tag, Favorite,
            TaskLaboratoryRelation, TaskMergeRelation, TaskCherryPickRelation,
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


def _add_task(session, name, **kwargs):
    from task_service.infrastructure.persistence.models import Task
    task = Task(
        name=name,
        status='completed',
        total_cases=0,
        created_at=kwargs.pop('created_at', datetime(2026, 1, 1, 10, 0, 0)),
        **kwargs,
    )
    session.add(task)
    session.flush()
    return task


def _tag(session, name, task_id):
    from task_service.infrastructure.persistence.models import TaskTag, Tag
    row = session.query(Tag).filter_by(name=name).first()
    if row is None:
        row = Tag(name=name)
        session.add(row)
        session.flush()
    session.add(TaskTag(task_id=task_id, tag_id=row.id))
    return row


def test_search_tasks_filters_tags_and_search_text(db):
    from task_service.infrastructure.persistence.models import Task
    from task_service.infrastructure.read_models.task_read_model import task_read_model

    session = get_db_session()
    try:
        t1 = _add_task(session, 'T1')
        t2 = _add_task(session, 'T2', description='语音场景描述')
        t3 = _add_task(session, 'T3')
        _tag(session, '远场', t1.id)
        _tag(session, '车载', t1.id)
        _tag(session, '远场', t3.id)
        session.commit()
        ids = (t1.id, t2.id, t3.id)
    finally:
        remove_db_session()

    # 标签 AND 语义：同时包含 远场 + 车载 仅 T1
    res = task_read_model.search_tasks(tags=['远场', '车载'], page=1, per_page=10)
    assert [item['id'] for item in res['items']] == [ids[0]]
    assert res['total'] == 1

    # 单标签 远场：T1、T3
    res = task_read_model.search_tasks(tags=['远场'], page=1, per_page=10)
    assert {item['id'] for item in res['items']} == {ids[0], ids[2]}

    # 搜索描述（语音）命中 T2；搜索标签名（远场）命中 T1/T3
    res = task_read_model.search_tasks(search='语音', page=1, per_page=10)
    assert {item['id'] for item in res['items']} == {ids[1]}
    res = task_read_model.search_tasks(search='车载', page=1, per_page=10)
    assert {item['id'] for item in res['items']} == {ids[0]}
    res = task_read_model.search_tasks(search='远场', page=1, per_page=10)
    assert {item['id'] for item in res['items']} == {ids[0], ids[2]}


def test_search_tasks_filters_device_and_case(db):
    from task_service.infrastructure.persistence.models import TaskCase, TaskDevice
    from task_service.infrastructure.read_models.task_read_model import task_read_model

    session = get_db_session()
    try:
        t1 = _add_task(session, 'DEV_TASK')
        t2 = _add_task(session, 'CASE_TASK')
        t3 = _add_task(session, 'PLAIN_TASK')
        session.add(TaskDevice(task_id=t1.id, device_id=11))
        session.add(TaskCase(
            task_id=t2.id,
            test_case_id='case-1',
            device_type='physical',
            device_id='12',
            deleted=False,
            execution_status='completed',
            evaluation_status='completed',
        ))
        session.commit()
        ids = (t1.id, t2.id, t3.id)
    finally:
        remove_db_session()

    # 被测设备：11 命中 T1；12 命中 T2；多选 OR 命中 T1 + T2
    res = task_read_model.search_tasks(device_ids=['11'], page=1, per_page=10)
    assert [item['id'] for item in res['items']] == [ids[0]]
    res = task_read_model.search_tasks(device_ids=['12'], page=1, per_page=10)
    assert [item['id'] for item in res['items']] == [ids[1]]
    res = task_read_model.search_tasks(device_ids=['11', '12'], page=1, per_page=10)
    assert {item['id'] for item in res['items']} == {ids[0], ids[1]}

    # 被测用例：命中包含该用例的任务
    res = task_read_model.search_tasks(case_ids=['case-1'], page=1, per_page=10)
    assert [item['id'] for item in res['items']] == [ids[1]]
    res = task_read_model.search_tasks(case_ids=['case-not-exist'], page=1, per_page=10)
    assert res['total'] == 0

    # 组合维度：设备 11 + 用例 case-1 无交集
    res = task_read_model.search_tasks(
        device_ids=['11'], case_ids=['case-1'], page=1, per_page=10)
    assert res['total'] == 0


def test_task_tags_set_and_batch_actions(db):
    from task_service.infrastructure.persistence.models import Task
    from task_service.infrastructure.read_models.task_read_model import task_read_model
    from task_service.infrastructure.persistence.task_repository import task_repository

    session = get_db_session()
    try:
        t1 = _add_task(session, 'TAG_A')
        t2 = _add_task(session, 'TAG_B')
        session.commit()
        tid1, tid2 = t1.id, t2.id
    finally:
        remove_db_session()

    set_current_user_id(101)
    set_current_user_permissions(['tag:create'])
    try:
        assert task_repository.set_task_tags(tid1, [' 远场 ', '车载', '远场', '']) is True
        assert task_repository.set_task_tags(tid2, ['车载']) is True
        row = task_read_model.search_tasks(search='TAG_A', page=1, per_page=10)['items'][0]
        assert set(row['tags']) == {'远场', '车载'}

        # 覆盖式设置：移除 车载，保留 远场
        assert task_repository.set_task_tags(tid1, ['远场']) is True
        row = task_read_model.search_tasks(search='TAG_A', page=1, per_page=10)['items'][0]
        assert row['tags'] == ['远场']

        # 批量追加 + 批量移除
        assert task_repository.add_tags_to_tasks([tid1, tid2], ['夜间']) == 2
        row = task_read_model.search_tasks(search='TAG_A', page=1, per_page=10)['items'][0]
        assert set(row['tags']) == {'远场', '夜间'}
        assert task_repository.remove_tags_from_tasks([tid1, tid2], ['夜间']) == 2
        row = task_read_model.search_tasks(search='TAG_A', page=1, per_page=10)['items'][0]
        assert row['tags'] == ['远场']
    finally:
        set_current_user_id(None)
        set_current_user_permissions(None)


def test_gateway_list_tasks_parses_multi_value_filters(monkeypatch):
    """网关 GET /tasks 支持逗号/重复参数：tags/device_ids/case_ids 透传 gRPC ACL，收藏人透出。"""
    from types import SimpleNamespace
    from starlette.datastructures import QueryParams
    from api_gateway.infrastructure.request_adapter import set_current_request
    from api_gateway.application.services.task import task_query_service as task_qs_mod

    captured = {}

    class _Acl:
        def list_tasks(self, **kwargs):
            captured.update(kwargs)
            return {'success': True, 'data': {
                'items': [{
                    'id': 1, 'name': 'T', 'status': 'completed',
                    'tags': ['远场'], 'is_favorite': True,
                    'favorite_user_ids': [7, 8],
                }],
                'total': 1, 'page': 1, 'per_page': 10, 'pages': 1,
            }}

    monkeypatch.setattr(task_qs_mod, '_task_acl', _Acl())
    params = QueryParams(
        'tags=远场,车载&tags=夜间&device_ids=11,12&case_ids=case-1&page=2&per_page=20'
    )
    state = SimpleNamespace(
        user_id=101, permissions=['*'], username='u', role_id=1, _json_body={},
    )
    set_current_request(SimpleNamespace(state=state, query_params=params))
    try:
        payload, http_code = task_qs_mod.TaskQueryService.get_all()
    finally:
        set_current_request(None)

    assert http_code == 200
    assert captured['tags'] == ['远场', '车载', '夜间']
    assert captured['device_ids'] == ['11', '12']
    assert captured['case_ids'] == ['case-1']
    assert captured['page'] == 2 and captured['per_page'] == 20
    item = payload['data']['items'][0]
    assert item['favorite_user_ids'] == [7, 8]
    assert item['is_favorite'] is True
