# -*- coding: utf-8 -*-
"""批量接口结构化计数单测：用例域 POST /testcases/batch（delete/restore/move_to_group）。

覆盖：
- data 返回结构化计数（deleted_count / restored_count / moved_count /
  skipped_count），原 message 保持兼容；
- 计数正确性：0 条、全部不存在、部分不存在/不可见（私有非 owner）跳过；
- 网关 TestCaseCommandService 原样透传结构化 data；无数据时保持 data=null。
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


def _repo():
    from task_service.infrastructure.persistence.testcase_repository import testcase_repository
    return testcase_repository


class _FakeIdempotencyStore:
    def __init__(self):
        self.records = {}

    def lookup(self, key):
        record = self.records.get(key)
        return dict(record) if record else None

    def reserve(self, key, ttl_seconds):
        if key in self.records:
            return False
        self.records[key] = {'status': 'processing'}
        return True

    def complete(self, key, response, ttl_seconds):
        self.records[key] = {'status': 'completed', 'response': dict(response)}

    def release(self, key):
        self.records.pop(key, None)


def _svc():
    from task_service.application.testcase.testcase_batch_service import TestCaseBatchService
    return TestCaseBatchService(repo=_repo(), idempotency_store=_FakeIdempotencyStore())


def _make_group(group_id='g-src', name='src', owner=100):
    _set_user(owner)
    repo = _repo()
    repo.create_group_and_commit(group_id, name, '', '')
    return group_id


def _make_case(case_id, group_id, owner=100, visibility='shared'):
    _set_user(owner)
    repo = _repo()
    repo.create_testcase({
        'id': case_id, 'name': case_id, 'group_id': group_id,
        'config': {'rounds': []}, 'algorithm_type': 'translation',
        'visibility': visibility,
    })
    repo.commit()
    return case_id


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


def _case_row(case_id):
    from task_service.infrastructure.persistence.models import TestCase
    session = get_db_session()
    try:
        return session.get(TestCase, case_id)
    finally:
        session.close()


class TestTestcaseBatchDeleteCounts:
    def test_delete_counts_skip_private_non_owner_and_missing(self):
        from task_service.infrastructure.persistence.models import TestCase
        gid = _make_group()
        own = _make_case('c-own', gid, owner=100)
        other = _make_case('c-other', gid, owner=200, visibility='private')
        _set_visibility(TestCase, other, 'private', owner=200)

        _set_user(100)
        resp = _svc().batch_action({
            'action': 'delete',
            'ids': [own, other, 'c-missing'],
            'idempotency_key': 'sc-delete-1',
        })

        assert resp['success'] is True
        assert resp['message'] == '已成功批量删除 3 个用例'
        assert resp['data'] == {'deleted_count': 1, 'skipped_count': 2}
        assert _case_row(own).deleted is True
        assert _case_row(other).deleted is False

    def test_delete_empty_ids_returns_zero_counts(self):
        _set_user(100)
        resp = _svc().batch_action({
            'action': 'delete', 'ids': [], 'idempotency_key': 'sc-delete-empty'})

        assert resp['success'] is True
        assert resp['message'] == '已成功批量删除 0 个用例'
        assert resp['data'] == {'deleted_count': 0, 'skipped_count': 0}

    def test_delete_all_missing_returns_zero_deleted(self):
        _set_user(100)
        resp = _svc().batch_action({
            'action': 'delete', 'ids': ['c-nope-1', 'c-nope-2'],
            'idempotency_key': 'sc-delete-missing'})

        assert resp['success'] is True
        assert resp['data'] == {'deleted_count': 0, 'skipped_count': 2}


class TestTestcaseBatchRestoreCounts:
    def test_restore_counts_only_deleted_visible_rows(self):
        from task_service.infrastructure.persistence.models import TestCase
        gid = _make_group()
        deleted_case = _make_case('c-del', gid, owner=100)
        live_case = _make_case('c-live', gid, owner=100)
        other_deleted = _make_case('c-other-del', gid, owner=200, visibility='private')
        _set_visibility(TestCase, other_deleted, 'private', owner=200)
        repo = _repo()
        _set_user(100)
        repo.soft_delete_testcases_by_ids([deleted_case])
        repo.commit()
        _set_user(200)
        repo.soft_delete_testcases_by_ids([other_deleted])
        repo.commit()

        _set_user(100)
        resp = _svc().batch_action({
            'action': 'restore',
            'ids': [deleted_case, live_case, other_deleted, 'c-missing'],
            'idempotency_key': 'sc-restore-1',
        })

        assert resp['success'] is True
        assert resp['message'] == '已成功恢复 1 个用例'
        assert resp['data'] == {'restored_count': 1, 'skipped_count': 3}
        assert _case_row(deleted_case).deleted is False
        assert _case_row(live_case).deleted is False
        assert _case_row(other_deleted).deleted is True

    def test_restore_empty_ids_returns_zero_counts(self):
        _set_user(100)
        resp = _svc().batch_action({
            'action': 'restore', 'ids': [], 'idempotency_key': 'sc-restore-empty'})

        assert resp['success'] is True
        assert resp['data'] == {'restored_count': 0, 'skipped_count': 0}


class TestTestcaseBatchMoveCounts:
    def test_move_counts_skip_private_non_owner_and_missing(self):
        from task_service.infrastructure.persistence.models import TestCase
        src_gid = _make_group('g-src', 'src', owner=100)
        target_gid = _make_group('g-target', 'target', owner=100)
        own = _make_case('c-mv-own', src_gid, owner=100)
        other = _make_case('c-mv-other', src_gid, owner=200, visibility='private')
        _set_visibility(TestCase, other, 'private', owner=200)

        _set_user(100)
        resp = _svc().batch_action({
            'action': 'move_to_group',
            'ids': [own, other, 'c-mv-missing'],
            'target_group_id': target_gid,
            'idempotency_key': 'sc-move-1',
        })

        assert resp['success'] is True
        assert resp['message'] == '已成功将 3 个用例移动至目标分组'
        assert resp['data'] == {'moved_count': 1, 'skipped_count': 2}
        assert _case_row(own).group_id == target_gid
        assert _case_row(other).group_id == src_gid


class TestTestcaseBatchGatewayPassThrough:
    def _invoke(self, monkeypatch, payload, acl_result):
        from api_gateway.application.services.testcase import testcase_command_service as gw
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

        monkeypatch.setattr(gw, '_testcase_acl', FakeAcl())
        adapter.set_current_request(_Req(payload))
        try:
            return gw.TestCaseCommandService.batch_action()
        finally:
            adapter.set_current_request(None)

    def test_gateway_passes_structured_counts(self, monkeypatch):
        body, http_code = self._invoke(
            monkeypatch,
            {'action': 'delete', 'ids': ['a', 'b']},
            {'success': True, 'message': '已成功批量删除 2 个用例',
             'data': {'deleted_count': 1, 'skipped_count': 1}},
        )
        assert http_code == 200
        assert body['success'] is True
        assert body['message'] == '已成功批量删除 2 个用例'
        assert body['data'] == {'deleted_count': 1, 'skipped_count': 1}

    def test_gateway_keeps_data_null_when_no_structured_payload(self, monkeypatch):
        body, http_code = self._invoke(
            monkeypatch,
            {'action': 'auto_generate_name', 'ids': ['a']},
            {'success': True, 'message': '已成功为 1 个用例自动生成名称', 'data': None},
        )
        assert http_code == 200
        assert body['success'] is True
        assert body.get('data') is None


class TestAsCountFallback:
    def test_non_int_repo_return_falls_back_zero(self, caplog):
        from unittest.mock import MagicMock
        from task_service.application.testcase.testcase_batch_service import (
            TestCaseBatchService,
        )
        repo = MagicMock()
        repo.soft_delete_testcases_by_ids.return_value = MagicMock()
        svc = TestCaseBatchService(
            repo=repo, idempotency_store=_FakeIdempotencyStore())
        with caplog.at_level('WARNING'):
            resp = svc.batch_action({
                'action': 'delete', 'ids': ['a'], 'idempotency_key': 'as-count-1'})

        assert resp['success'] is True
        assert resp['data'] == {'deleted_count': 0, 'skipped_count': 1}
        assert any('非整数计数' in r.getMessage() for r in caplog.records)
