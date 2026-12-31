# -*- coding: utf-8 -*-
"""批量接口结构化计数单测：任务域 POST /tasks/batch-action action=delete。

覆盖：
- data 返回 deleted_count / skipped_count，原 message 保持兼容；
- 计数正确性：全部可删、部分不存在/不可见（私有非 owner）跳过、0 条、
  全部不存在、重复 id 去重；
- 网关 TaskCommandService 原样透传 data 结构化计数。
"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from shared.infrastructure.user_context import (
    set_current_user_id, set_current_user_is_admin,
)
from shared.models.database import Base, init_db, get_engine, get_db_session

_TABLES = None


def _ensure_tables():
    init_db(pool_size=2)
    global _TABLES
    if _TABLES is None:
        from task_service.infrastructure.persistence.models import (
            Task, TaskTag, TaskCase, TaskDevice, TaskAPI, TaskMergeRelation,
            TestResult, Tag, TagCategory, TestCaseGroup, TestCase, TestCaseTag,
            Favorite, Log, PublishedTask, TaskCherryPickRelation,
        )
        _TABLES = [t.__table__ for t in (
            Task, TaskTag, TaskCase, TaskDevice, TaskAPI, TaskMergeRelation,
            TestResult, TagCategory, Tag, TestCaseGroup, TestCase, TestCaseTag,
            Favorite, Log, PublishedTask, TaskCherryPickRelation,
        )]
        Base.metadata.create_all(bind=get_engine(), tables=_TABLES)
    return _TABLES


@pytest.fixture(autouse=True)
def _cleanup():
    _ensure_tables()
    session = get_db_session()
    try:
        for table in reversed(_TABLES):
            session.execute(table.delete())
        session.commit()
    finally:
        session.close()
    yield
    set_current_user_id(None)
    set_current_user_is_admin(False)


def _set_user(user_id=None, is_admin=False):
    set_current_user_id(user_id)
    set_current_user_is_admin(is_admin)


def _make_task(owner_id, name='task'):
    from task_service.infrastructure.persistence.task_repository import task_repository
    return task_repository.create_task_with_relations(
        name=name, description='', config={}, algorithm_type='translation',
        algorithm_params={}, case_ids=[], device_ids=[], api_ids=[],
        created_by=owner_id,
    )


def _set_visibility(table, row_id, visibility, owner=None):
    from sqlalchemy import update
    session = get_db_session()
    try:
        values = {'visibility': visibility}
        if owner is not None:
            values['created_by_user_id'] = owner
        session.execute(update(table).where(table.id == row_id).values(**values))
        session.commit()
    finally:
        session.close()


def _task_deleted(task_id):
    from task_service.infrastructure.persistence.models import Task
    session = get_db_session()
    try:
        return session.get(Task, task_id).deleted
    finally:
        session.close()


class TestTaskBatchDeleteStructuredCounts:
    def _svc(self):
        from task_service.application.task.task_crud_service import task_crud_service
        return task_crud_service

    def test_delete_returns_counts_and_skips_private_non_owner(self):
        from task_service.infrastructure.persistence.models import Task
        _set_user(100)
        own = _make_task(100, 'own')
        _set_user(200)
        other = _make_task(200, 'other-private')
        _set_visibility(Task, other, 'private', owner=200)

        _set_user(100)
        result = self._svc().batch_action({
            'action': 'delete',
            'task_ids': [own, other, 999999],
        })

        assert result['success'] is True
        assert result['message'] == '成功删除 1 个任务'  # 原 message 兼容
        assert result['data'] == {'deleted_count': 1, 'skipped_count': 2}
        assert _task_deleted(own) is True
        assert _task_deleted(other) is False

    def test_delete_empty_ids_returns_zero_counts(self):
        _set_user(100)
        result = self._svc().batch_action({'action': 'delete', 'task_ids': []})

        assert result['success'] is True
        assert result['message'] == '成功删除 0 个任务'
        assert result['data'] == {'deleted_count': 0, 'skipped_count': 0}

    def test_delete_all_missing_returns_zero_deleted(self):
        _set_user(100)
        result = self._svc().batch_action({
            'action': 'delete', 'task_ids': [888888, 999999]})

        assert result['success'] is True
        assert result['data'] == {'deleted_count': 0, 'skipped_count': 2}

    def test_delete_duplicate_ids_deduped_in_skipped_count(self):
        _set_user(100)
        tid = _make_task(100, 'dup')
        result = self._svc().batch_action({
            'action': 'delete', 'task_ids': [tid, tid]})

        assert result['success'] is True
        assert result['data'] == {'deleted_count': 1, 'skipped_count': 0}


class TestTaskBatchGatewayPassThrough:
    def _invoke(self, monkeypatch, payload, acl_result):
        from api_gateway.application.services.task import task_command_service as gw
        from api_gateway.infrastructure import request_adapter as adapter

        class _State:
            def __init__(self, body):
                self._json_body = body

        class _Req:
            def __init__(self, body):
                self.state = _State(body)
                self.headers = {}
                self.method = 'POST'
                self.query_params = {}

        class FakeAcl:
            def batch_action(self, data):
                return acl_result

        monkeypatch.setattr(gw, '_task_acl', FakeAcl())
        adapter.set_current_request(_Req(payload))
        try:
            return gw.TaskCommandService.batch_action()
        finally:
            adapter.set_current_request(None)

    def test_gateway_passes_structured_counts(self, monkeypatch):
        body, http_code = self._invoke(
            monkeypatch,
            {'action': 'delete', 'task_ids': [1, 2, 3]},
            {'success': True, 'message': '成功删除 2 个任务',
             'data': {'deleted_count': 2, 'skipped_count': 1}},
        )
        assert http_code == 200
        assert body['success'] is True
        assert body['message'] == '成功删除 2 个任务'
        assert body['data'] == {'deleted_count': 2, 'skipped_count': 1}
