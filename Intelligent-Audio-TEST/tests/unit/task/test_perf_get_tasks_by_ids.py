# -*- coding: utf-8 -*-
"""Perf：task_service GetTasksByIds 批量按 ID 读 Task 单测。"""
import os
from types import SimpleNamespace

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from shared.models.database import (
    Base, init_db, get_engine, get_db_session, remove_db_session,
)
from shared.utils.grpc_json import loads as grpc_loads


@pytest.fixture()
def task_table():
    init_db(pool_size=2)
    from task_service.infrastructure.persistence.models import Task
    Base.metadata.create_all(bind=get_engine(), tables=[Task.__table__])
    session = get_db_session()
    try:
        session.execute(Task.__table__.delete())
        session.commit()
    finally:
        remove_db_session()
    yield Task
    session = get_db_session()
    try:
        session.execute(Task.__table__.delete())
        session.commit()
    finally:
        remove_db_session()


def test_get_tasks_by_ids_preserves_order_and_skips_missing(task_table):
    from task_service.interfaces.grpc.task_data_service import TaskDataServiceServicer
    session = get_db_session()
    try:
        t1 = task_table(name='批量A', status='completed', total_cases=1)
        t2 = task_table(name='批量B', status='failed', total_cases=2)
        session.add_all([t1, t2])
        session.commit()
        ids = (t1.id, t2.id)
    finally:
        remove_db_session()

    servicer = TaskDataServiceServicer()
    resp = servicer.GetTasksByIds(
        SimpleNamespace(task_ids=[ids[1], 999999, ids[0]]))
    assert resp.success is True
    items = grpc_loads(resp.data, [])
    assert [it['id'] for it in items] == [ids[1], ids[0]]
    assert [it['name'] for it in items] == ['批量B', '批量A']
    assert items[0]['total_cases'] == 2

    empty = servicer.GetTasksByIds(SimpleNamespace(task_ids=[]))
    assert empty.success is True
    assert grpc_loads(empty.data, []) == []
