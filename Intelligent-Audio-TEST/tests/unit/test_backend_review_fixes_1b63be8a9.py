# -*- coding: utf-8 -*-
"""1b63be8a9 后端代码评审 P1/P2/P3 修复回归单测。

覆盖范围（与评审清单一一对应）：
- P1 算法关联守卫（服务端）：设备 supported_algorithms（创建/更新）、评估主维度
  associated_algorithms（创建/更新）、用例 algorithm_type（创建/更新/Schema/
  导入）、音频 URL 导入 algorithm_type、导入类接口 default_algorithm_type 缺省
  策略、算法不存在 400、非 list 400。
- P2 批量标签权限：task:batch 路由口径不变（后端无遗漏）；自由输入标签新建/
  恢复需 tag:create（无权限 403，复用既有标签不要求该权限）。
- P3 add_tags_to_tasks/remove_tags_from_tasks 返回实际新增/删除关联数、跳过已存在
  或不存在的关联且无变化不刷新 updated_at；不可见任务过滤后 400 文案修正；
  评估维度导入「权重」写维度自身、算法关联权重固定 1.0；update_existing 补齐
  关联算法。

DB：进程级 SQLite（tests/conftest.py 注入），按需建表/清理；算法存在性用例按
需创建 algorithm_definitions 表并 seed。涉及 gRPC 的路径全部用替身/桩隔离。
"""
import io
import logging
import os
import tempfile
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from sqlalchemy import text  # noqa: E402

from shared.infrastructure.user_context import (  # noqa: E402
    has_current_user_permission,
    permissions_metadata,
    set_current_user_id,
    set_current_user_is_admin,
    set_current_user_permissions,
)
from shared.utils.algorithm_association import (  # noqa: E402
    AlgorithmExistenceCheckError,
    algorithm_definition_exists,
    validate_algorithm_type_exists,
    validate_algorithm_types_exist,
)


# ======================================================================
# 通用夹具
# ======================================================================

_TASK_TABLES = None


def _ensure_task_tables():
    global _TASK_TABLES
    if _TASK_TABLES is None:
        from shared.models.database import Base, get_engine, init_db
        if get_engine() is None:
            init_db(pool_size=2)
        from task_service.infrastructure.persistence.models import (
            Task, TaskCase, TaskDevice, TaskAPI, TaskTag, Tag, Favorite,
            TaskLaboratoryRelation, TaskMergeRelation, TaskCherryPickRelation,
        )
        _TASK_TABLES = [t.__table__ for t in (
            Task, TaskCase, TaskDevice, TaskAPI, TaskTag, Tag, Favorite,
            TaskLaboratoryRelation, TaskMergeRelation, TaskCherryPickRelation,
        )]
        Base.metadata.create_all(bind=get_engine(), tables=_TASK_TABLES)
    return _TASK_TABLES


def _cleanup_task_tables():
    from shared.models.database import get_db_session, remove_db_session
    session = get_db_session()
    try:
        for table in reversed(_TASK_TABLES):
            session.execute(table.delete())
        session.commit()
    finally:
        remove_db_session()


def _engine():
    from shared.models.database import get_engine, init_db
    if get_engine() is None:
        init_db(pool_size=2)
    return get_engine()


def _drop_algorithm_table():
    try:
        with _engine().begin() as conn:
            conn.execute(text('DROP TABLE IF EXISTS algorithm_definitions'))
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_context_and_algorithm_table():
    """每用例清理身份上下文并确保算法表默认不存在（存在性用例自行创建）。"""
    set_current_user_id(None)
    set_current_user_is_admin(False)
    set_current_user_permissions(None)
    _drop_algorithm_table()
    yield
    set_current_user_id(None)
    set_current_user_is_admin(False)
    set_current_user_permissions(None)
    _drop_algorithm_table()


@pytest.fixture()
def algorithm_defs():
    """创建 algorithm_definitions 表并 seed asr（未软删）。"""
    from shared.models.database import Base, get_db_session, remove_db_session
    from algorithm_service.infrastructure.persistence.models import (
        AlgorithmDefinition,
    )
    engine = _engine()
    Base.metadata.create_all(bind=engine, tables=[AlgorithmDefinition.__table__])
    session = get_db_session()
    try:
        session.query(AlgorithmDefinition).delete()
        session.add(AlgorithmDefinition(
            type='asr', name='ASR', status='online', deleted=False))
        session.commit()
    finally:
        remove_db_session()
    yield engine


@pytest.fixture()
def task_db():
    tables = _ensure_task_tables()
    _cleanup_task_tables()
    yield tables
    _cleanup_task_tables()


def _add_task(session, name='任务', **kwargs):
    from task_service.infrastructure.persistence.models import Task
    task = Task(
        name=name, status='completed', total_cases=0,
        created_at=kwargs.pop('created_at', datetime(2026, 1, 1, 10, 0, 0)),
        **kwargs,
    )
    session.add(task)
    session.flush()
    return task


def _session():
    from shared.models.database import get_db_session
    return get_db_session()


def _remove_session():
    from shared.models.database import remove_db_session
    remove_db_session()


def _fake_request(json_body=None, form=None, files=None):
    state = SimpleNamespace(
        user_id=101, permissions=['*'], username='tester', role_id=1,
        _json_body=json_body if json_body is not None else {},
        _form_data=form or {},
        _files=files or {},
    )
    return SimpleNamespace(state=state, query_params={})


class _FakeUpload:
    def __init__(self, filename, data=b''):
        self.filename = filename
        self.file = io.BytesIO(data)


# ======================================================================
# P2/P3：任务标签权限、批量增删计数、不可见过滤文案
# ======================================================================

class TestTaskTagsReviewFixes:

    def test_free_input_tag_create_requires_permission(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag, TaskTag
        from task_service.infrastructure.persistence.task_repository import task_repository

        session = _session()
        task = _add_task(session, '标签权限任务', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:update'])
        svc = TaskCrudService()
        resp = svc.update(tid, {'name': '不应落库', 'tags': ['自由新标签']})
        assert resp['success'] is False and resp['code'] == 403, resp
        assert 'tag:create' in resp['message'] and '请先' in resp['message']

        session = _session()
        try:
            assert session.query(Tag).filter_by(name='自由新标签').first() is None
            t = session.get(type(task), tid)
            assert t.name == '标签权限任务', '无权限失败不应部分更新名称'
            assert session.query(TaskTag).filter_by(task_id=tid).count() == 0
        finally:
            _remove_session()

        # 有 tag:create 时行为不变：允许新建
        set_current_user_permissions(['task:update', 'tag:create'])
        resp = svc.update(tid, {'tags': ['自由新标签']})
        assert resp['success'] is True, resp
        session = _session()
        try:
            assert session.query(Tag).filter_by(name='自由新标签').first() is not None
        finally:
            _remove_session()

    def test_existing_tag_reuse_needs_no_tag_create_permission(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag, TaskTag

        session = _session()
        task = _add_task(session, '复用标签任务', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.add(Tag(name='已有标签'))
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions([])
        resp = TaskCrudService().update(tid, {'tags': ['已有标签']})
        assert resp['success'] is True, resp
        session = _session()
        try:
            assert session.query(TaskTag).filter_by(task_id=tid).count() == 1
        finally:
            _remove_session()

    def test_restore_soft_deleted_tag_requires_tag_create(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag

        session = _session()
        task = _add_task(session, '恢复标签任务', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.add(Tag(name='已删除标签', deleted=True,
                        deleted_at=datetime(2025, 1, 1, 0, 0, 0)))
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:update'])
        svc = TaskCrudService()
        resp = svc.update(tid, {'tags': ['已删除标签']})
        assert resp['success'] is False and resp['code'] == 403, resp

        set_current_user_permissions(['task:update', 'tag:create'])
        resp = svc.update(tid, {'tags': ['已删除标签']})
        assert resp['success'] is True, resp
        session = _session()
        try:
            tag = session.query(Tag).filter_by(name='已删除标签').first()
            assert tag.deleted is False and tag.deleted_at is None
        finally:
            _remove_session()

    def test_permission_context_missing_allows_tag_create_with_warning(self, task_db, caplog):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag, TaskTag

        session = _session()
        task = _add_task(session, '无权限上下文', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(None)
        with caplog.at_level(logging.WARNING,
                             logger='shared.infrastructure.user_context'):
            resp = TaskCrudService().update(tid, {'tags': ['新标签']})
        assert resp['success'] is True, resp
        assert any(
            '权限上下文' in rec.getMessage() and 'tag:create' in rec.getMessage()
            for rec in caplog.records
        ), caplog.text
        session = _session()
        try:
            tag = session.query(Tag).filter_by(name='新标签').first()
            assert tag is not None
            assert session.query(TaskTag).filter_by(task_id=tid).count() == 1
        finally:
            _remove_session()

    def test_duplicate_name_soft_deleted_and_active_reuses_active_without_permission(
            self, task_db):
        """同名软删 Tag + 有效 Tag 脏数据：优先复用有效行，不要求 tag:create。"""
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag, TaskTag
        from task_service.infrastructure.persistence.task_repository import task_repository

        session = _session()
        task = _add_task(session, '同名脏数据任务', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        # 先插软删行、再插有效行（旧实现 .first() 会随机命中软删行）
        soft = Tag(name='重复标签', deleted=True,
                   deleted_at=datetime(2025, 1, 1, 0, 0, 0))
        session.add(soft)
        session.flush()
        active = Tag(name='重复标签', deleted=False)
        session.add(active)
        session.flush()
        soft_id, active_id = soft.id, active.id
        assert soft_id != active_id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions([])
        resp = TaskCrudService().update(tid, {'tags': ['重复标签']})
        assert resp['success'] is True, resp
        session = _session()
        try:
            link = session.query(TaskTag).filter_by(task_id=tid).one()
            assert link.tag_id == active_id, '应关联有效 Tag 行而非软删行'
            assert session.get(Tag, soft_id).deleted is True, '软删行不应被恢复'
            assert session.get(Tag, active_id).deleted is False
        finally:
            _remove_session()

        # 批量追加路径同样优先复用有效行（无 tag:create）
        session = _session()
        try:
            session.query(TaskTag).filter_by(task_id=tid).delete(
                synchronize_session=False)
            session.commit()
        finally:
            _remove_session()
        set_current_user_permissions([])
        assert task_repository.add_tags_to_tasks([tid], ['重复标签']) == 1
        session = _session()
        try:
            link = session.query(TaskTag).filter_by(task_id=tid).one()
            assert link.tag_id == active_id
        finally:
            _remove_session()

    def test_update_tags_non_list_400(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        session = _session()
        task = _add_task(session, '标签类型任务', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['*'])
        svc = TaskCrudService()
        for bad in ('abc', 123, {'a': 1}, [1], ['ok', 2]):
            resp = svc.update(tid, {'tags': bad})
            assert resp['success'] is False and resp['code'] == 400, (bad, resp)
            assert 'tags' in resp['message']

    def test_batch_action_tags_non_list_400(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        session = _session()
        task = _add_task(session, '批量标签类型', created_by_user_id=101,
                         visibility='shared')
        tid = task.id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['*'])
        svc = TaskCrudService()
        for action in ('add_tags', 'remove_tags'):
            for bad in ('abc', 123, [1]):
                resp = svc.batch_action({
                    'action': action, 'task_ids': [tid], 'tags': bad})
                assert resp['success'] is False and resp['code'] == 400, (action, bad, resp)
                assert 'tags' in resp['message']

    def test_batch_add_remove_actual_counts_and_noop_keeps_updated_at(self, task_db):
        from task_service.infrastructure.persistence.models import Tag, Task, TaskTag
        from task_service.infrastructure.persistence.task_repository import task_repository

        session = _session()
        t1 = _add_task(session, '计数任务1', created_by_user_id=101,
                       visibility='shared')
        t2 = _add_task(session, '计数任务2', created_by_user_id=101,
                       visibility='shared')
        tag_exist = Tag(name='车载')
        session.add(tag_exist)
        session.flush()
        session.add(TaskTag(task_id=t1.id, tag_id=tag_exist.id))
        session.commit()
        tid1, tid2 = t1.id, t2.id
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['*'])

        # t1 已有「车载」→ 实际新增：t1 夜间(1) + t2 车载/夜间(2) = 3 条关联
        added = task_repository.add_tags_to_tasks([tid1, tid2], ['车载', '夜间'])
        assert added == 3, added

        # 幂等再追加：无新增，返回 0，且不改 updated_at
        session = _session()
        try:
            old_ts = datetime(2020, 1, 1, 0, 0, 0)
            session.query(Task).filter(Task.id.in_([tid1, tid2])).update(
                {'updated_at': old_ts, 'updated_by_user_id': 999},
                synchronize_session=False)
            session.commit()
        finally:
            _remove_session()

        assert task_repository.add_tags_to_tasks([tid1, tid2], ['车载', '夜间']) == 0
        session = _session()
        try:
            for tid in (tid1, tid2):
                row = session.get(Task, tid)
                assert row.updated_at == old_ts
                assert row.updated_by_user_id == 999
        finally:
            _remove_session()

        # 移除不存在的标签：跳过，返回 0，不改 updated_at
        assert task_repository.remove_tags_from_tasks([tid1, tid2], ['不存在的标签']) == 0
        session = _session()
        try:
            assert session.get(Task, tid1).updated_at == old_ts
        finally:
            _remove_session()

        # 移除已有标签：2 个任务 × 2 标签 = 4 条关联
        removed = task_repository.remove_tags_from_tasks([tid1, tid2], ['车载', '夜间'])
        assert removed == 4, removed
        session = _session()
        try:
            assert session.query(TaskTag).filter(
                TaskTag.task_id.in_([tid1, tid2])).count() == 0
        finally:
            _remove_session()

        # 再次移除：0 条，不改 updated_at
        session = _session()
        try:
            old_ts2 = datetime(2020, 2, 2, 0, 0, 0)
            session.query(Task).filter(Task.id.in_([tid1, tid2])).update(
                {'updated_at': old_ts2}, synchronize_session=False)
            session.commit()
        finally:
            _remove_session()
        assert task_repository.remove_tags_from_tasks([tid1, tid2], ['车载']) == 0
        session = _session()
        try:
            assert session.get(Task, tid1).updated_at == old_ts2
        finally:
            _remove_session()

    def test_batch_action_returns_updated_count_and_creates_tag(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        session = _session()
        t1 = _add_task(session, '批量服务1', created_by_user_id=101, visibility='shared')
        t2 = _add_task(session, '批量服务2', created_by_user_id=101, visibility='shared')
        session.commit()
        ids = [t1.id, t2.id]
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:batch', 'tag:create'])
        svc = TaskCrudService()
        resp = svc.batch_action({'action': 'add_tags', 'task_ids': ids, 'tags': ['批量新标签']})
        assert resp['success'] is True, resp
        assert resp['data']['updated_count'] == 2

        resp2 = svc.batch_action({'action': 'add_tags', 'task_ids': ids, 'tags': ['批量新标签']})
        assert resp2['success'] is True and resp2['data']['updated_count'] == 0

        resp3 = svc.batch_action({'action': 'remove_tags', 'task_ids': ids, 'tags': ['批量新标签']})
        assert resp3['success'] is True and resp3['data']['updated_count'] == 2

    def test_batch_action_requires_tag_create_for_new_tag_only(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Tag
        session = _session()
        t1 = _add_task(session, '批量权限1', created_by_user_id=101, visibility='shared')
        session.add(Tag(name='已存在标签'))
        session.commit()
        tid = t1.id
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:batch'])

        svc = TaskCrudService()
        # 新建标签无 tag:create → 403
        resp = svc.batch_action({
            'action': 'add_tags', 'task_ids': [tid], 'tags': ['不存在的新标签']})
        assert resp['success'] is False and resp['code'] == 403, resp
        assert 'tag:create' in resp['message']

        # 复用已有标签无需 tag:create
        resp2 = svc.batch_action({
            'action': 'add_tags', 'task_ids': [tid], 'tags': ['已存在标签']})
        assert resp2['success'] is True and resp2['data']['updated_count'] == 1

    def test_batch_action_invisible_task_empty_message(self, task_db):
        from task_service.application.task.task_crud_service import TaskCrudService
        from task_service.infrastructure.persistence.models import Task, Tag
        session = _session()
        private_task = _add_task(session, '他人私有任务', created_by_user_id=200,
                                 visibility='private')
        visible_task = _add_task(session, '共享任务', created_by_user_id=200,
                                 visibility='shared')
        tid_private, tid_visible = private_task.id, visible_task.id
        session.commit()
        _remove_session()

        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:batch', 'tag:create'])
        svc = TaskCrudService()

        # 仅不可见任务 → 400 文案明确「不存在或无权访问（不可见）」，不再说缺少 task_ids
        resp = svc.batch_action({
            'action': 'add_tags', 'task_ids': [tid_private], 'tags': ['x']})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '缺少 task_ids' not in resp['message']
        assert '不可见' in resp['message'] or '无权访问' in resp['message']
        session = _session()
        try:
            assert session.query(Tag).filter_by(name='x').first() is None
        finally:
            _remove_session()

        # 未传 task_ids 仍报缺少 task_ids
        resp_missing = svc.batch_action({'action': 'add_tags', 'task_ids': [], 'tags': ['x']})
        assert resp_missing['success'] is False and resp_missing['code'] == 400
        assert '缺少 task_ids' in resp_missing['message']

        # 可见 + 不可见混合：仅可见任务生效
        resp_mix = svc.batch_action({
            'action': 'add_tags',
            'task_ids': [tid_private, tid_visible],
            'tags': ['混合'],
        })
        assert resp_mix['success'] is True, resp_mix
        assert resp_mix['data']['updated_count'] == 1
        session = _session()
        try:
            row = session.get(Task, tid_private)
            assert row.tags == []
        finally:
            _remove_session()

    def test_permission_context_helpers_and_metadata(self, task_db, caplog):
        set_current_user_id(101)
        set_current_user_is_admin(False)
        set_current_user_permissions(['task:batch'])
        assert has_current_user_permission('task:batch') is True
        assert has_current_user_permission('tag:create') is False
        meta = dict(permissions_metadata())
        assert meta.get('x-user-permissions') == '["task:batch"]'

        set_current_user_permissions(None)
        with caplog.at_level(logging.WARNING,
                             logger='shared.infrastructure.user_context'):
            assert has_current_user_permission('task:batch') is True
        assert any(
            '权限上下文' in rec.getMessage() and 'task:batch' in rec.getMessage()
            for rec in caplog.records
        ), caplog.text
        assert permissions_metadata() == []

        set_current_user_is_admin(True)
        assert has_current_user_permission('tag:create') is True


# ======================================================================
# P1：设备 supported_algorithms 服务端校验
# ======================================================================

class _DeviceRepoStub:
    def __init__(self):
        self.created = []
        self.updated = []

    def create_device(self, data):
        self.created.append(data)
        return SimpleNamespace(id=1, system=data.get('system'),
                               serial_number=data.get('serial_number'))

    def get_device(self, device_id):
        return SimpleNamespace(id=device_id)

    def update_device(self, device_id, data):
        self.updated.append((device_id, data))
        return SimpleNamespace(id=device_id)

    def update_device_status(self, *a, **k):
        return True


def _device_create_payload(**overrides):
    payload = {
        'name': '设备D', 'model': 'M1', 'type': 'physical',
        'system': 'Android', 'system_version': '14',
        'app_name': 'app', 'app_version': '1.0',
    }
    payload.update(overrides)
    return payload


class TestDeviceAlgorithmGuard:

    def test_gateway_create_missing_supported_algorithms_400(self):
        from api_gateway.application.services.device import device_command_service as mod
        from api_gateway.infrastructure.request_adapter import set_current_request
        calls = []
        monkeypatch_acl = SimpleNamespace(
            create=lambda data: calls.append(data) or {'success': True, 'data': {'id': 1}})
        old_acl = mod._device_acl
        mod._device_acl = monkeypatch_acl
        set_current_request(_fake_request(json_body=_device_create_payload()))
        try:
            payload, http_code = mod.DeviceCommandService.create()
        finally:
            mod._device_acl = old_acl
            set_current_request(None)
        assert http_code == 400 and payload['success'] is False
        assert 'supported_algorithms' in payload['message']
        assert '算法' in payload['message']
        assert calls == []

    def test_gateway_create_empty_supported_algorithms_400(self):
        from api_gateway.application.services.device import device_command_service as mod
        from api_gateway.infrastructure.request_adapter import set_current_request
        old_acl = mod._device_acl
        mod._device_acl = SimpleNamespace(create=lambda data: {'success': True, 'data': {'id': 1}})
        set_current_request(_fake_request(
            json_body=_device_create_payload(supported_algorithms=[])))
        try:
            payload, http_code = mod.DeviceCommandService.create()
        finally:
            mod._device_acl = old_acl
            set_current_request(None)
        assert http_code == 400 and payload['success'] is False
        assert 'supported_algorithms' in payload['message']

    def test_service_create_missing_or_empty_returns_400(self):
        from device_service.application.commands import device_command_service as mod
        repo = _DeviceRepoStub()
        svc = mod.DeviceCommandService(repo=repo)
        for bad in (None, [], ['', '  '], 'asr'):
            data = _device_create_payload()
            if bad is not None:
                data['supported_algorithms'] = bad
            resp = svc.create(data)
            assert resp['success'] is False and resp['code'] == 400, (bad, resp)
            assert 'supported_algorithms' in resp['message']
        assert repo.created == []

    def test_service_create_unknown_algorithm_400(self, algorithm_defs):
        from device_service.application.commands import device_command_service as mod
        repo = _DeviceRepoStub()
        svc = mod.DeviceCommandService(repo=repo)
        resp = svc.create(_device_create_payload(supported_algorithms=['no_such_algo']))
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'supported_algorithms' in resp['message']
        assert '不存在' in resp['message']
        assert repo.created == []

    def test_service_create_valid_algorithm_succeeds(self, algorithm_defs, monkeypatch):
        from device_service.application.commands import device_command_service as mod
        repo = _DeviceRepoStub()
        svc = mod.DeviceCommandService(repo=repo)
        monkeypatch.setattr(mod, 'refresh_stats_cache', lambda *a, **k: None)
        from device_service.infrastructure.drivers.driver_factory import device_driver_factory
        monkeypatch.setattr(device_driver_factory, 'get_driver_by_system', lambda system: None)
        resp = svc.create(_device_create_payload(supported_algorithms=[' asr ']))
        assert resp['success'] is True, resp
        assert repo.created[0]['supported_algorithms'] == ['asr']

    def test_service_update_empty_or_unknown_400_and_omitted_allowed(self, algorithm_defs):
        from device_service.application.commands import device_command_service as mod
        repo = _DeviceRepoStub()
        svc = mod.DeviceCommandService(repo=repo)
        resp = svc.update(1, {'supported_algorithms': []})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'supported_algorithms' in resp['message']

        resp = svc.update(1, {'supported_algorithms': ['bogus']})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '不存在' in resp['message']

        # 未携带 supported_algorithms 的更新不强制（兼容存量）
        resp = svc.update(1, {'name': '改名'})
        assert resp['success'] is True, resp
        assert repo.updated[-1][1] == {'name': '改名'}

        resp = svc.update(1, {'supported_algorithms': ['asr']})
        assert resp['success'] is True, resp
        assert repo.updated[-1][1]['supported_algorithms'] == ['asr']

    def test_schema_rejects_empty_and_blank(self):
        from pydantic import ValidationError
        from api_gateway.schemas.device import DeviceCreateSchema, DeviceUpdateSchema
        with pytest.raises(ValidationError, match='supported_algorithms'):
            DeviceCreateSchema.model_validate(_device_create_payload(supported_algorithms=[]))
        with pytest.raises(ValidationError, match='supported_algorithms'):
            DeviceUpdateSchema.model_validate({'supported_algorithms': [' ']})
        schema = DeviceCreateSchema.model_validate(
            _device_create_payload(supported_algorithms=[' asr ']))
        assert schema.supported_algorithms == ['asr']


# ======================================================================
# P1：用例 algorithm_type 服务端校验（Schema / 服务 / 导入）
# ======================================================================

class _FakeTag:
    def __init__(self, name):
        self.name = name


class _FakeTC:
    def __init__(self, tc_id='c1', algorithm_type='asr'):
        self.id = tc_id
        self.name = '用例'
        self.description = None
        self.group_id = 'g1'
        self.config = {'rounds': []}
        self.algorithm_params = None
        self.reference_params = None
        self.algorithm_type = algorithm_type
        self.strategy_id = None
        self.strategy_overrides = None
        self.tags = []
        self.visibility = 'shared'
        self.created_by_user_id = 101
        self.updated_by_user_id = None
        self.current_revision_no = 0
        self.current_version_name = None
        self.created_at = datetime(2026, 1, 1, 0, 0, 0)
        self.updated_at = datetime(2026, 1, 1, 0, 0, 0)


class _TestCaseRepoStub:
    def __init__(self, tc=None):
        self.tc = tc
        self.created_payload = None
        self.flushed = False
        self.committed = False

    def get_testcase(self, tc_id):
        return self.tc if self.tc is not None and tc_id == self.tc.id else None

    def get_group_by_name(self, name):
        return None

    def create_group(self, *a, **k):
        return None

    def create_testcase(self, data):
        self.created_payload = data
        self.tc = _FakeTC(data['id'], data.get('algorithm_type'))
        self.tc.name = data['name']
        self.tc.config = data.get('config') or {}
        return self.tc

    def set_testcase_tags(self, tc, tags):
        tc.tags = [_FakeTag(t) for t in (tags or [])]

    def flush(self):
        self.flushed = True

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


class TestTestCaseAlgorithmGuard:

    def test_create_schema_requires_non_empty_algorithm_type(self):
        from pydantic import ValidationError
        from api_gateway.schemas.testcase import TestCaseCreateSchema
        with pytest.raises(ValidationError, match='algorithm_type'):
            TestCaseCreateSchema.model_validate({'name': 'c', 'group_id': 'g'})
        with pytest.raises(ValidationError, match='algorithm_type'):
            TestCaseCreateSchema.model_validate(
                {'name': 'c', 'group_id': 'g', 'algorithm_type': '  '})
        ok = TestCaseCreateSchema.model_validate(
            {'name': 'c', 'group_id': 'g', 'algorithm_type': ' asr '})
        assert ok.algorithm_type == 'asr'

    def test_update_schema_empty_rejected_but_omitted_allowed(self):
        from pydantic import ValidationError
        from api_gateway.schemas.testcase import TestCaseUpdateSchema
        with pytest.raises(ValidationError, match='algorithm_type'):
            TestCaseUpdateSchema.model_validate({'algorithm_type': ''})
        schema = TestCaseUpdateSchema.model_validate({'name': 'x'})
        assert schema.algorithm_type is None
        ok = TestCaseUpdateSchema.model_validate({'algorithm_type': ' asr '})
        assert ok.algorithm_type == 'asr'

    def test_service_create_missing_400(self):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub()
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.create({'name': '用例', 'group_id': 'g1', 'config': {'rounds': []}})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'algorithm_type' in resp['message']
        assert repo.created_payload is None

    def test_service_create_unknown_algorithm_400(self, algorithm_defs):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub()
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.create({'name': '用例', 'group_id': 'g1',
                           'config': {'rounds': []}, 'algorithm_type': 'bogus'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '不存在' in resp['message']
        assert repo.created_payload is None

    def test_service_create_valid_algorithm_persisted(self, algorithm_defs):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub()
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.create({'name': '用例', 'group_id': 'g1',
                           'config': {'rounds': []}, 'algorithm_type': ' asr '})
        assert resp['success'] is True, resp
        assert repo.created_payload['algorithm_type'] == 'asr'

    def test_service_update_empty_400_and_omitted_allowed(self, monkeypatch):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('c1'))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.update('c1', {'algorithm_type': ''})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'algorithm_type' in resp['message']

        # 未携带 algorithm_type 的既有更新不强制（兼容存量用例）
        resp2 = svc.update('c1', {'name': '改名'})
        assert resp2['success'] is True, resp2
        assert repo.tc.name == '改名'

    def test_service_update_unknown_algorithm_400(self, algorithm_defs):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('c1'))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.update('c1', {'algorithm_type': 'bogus'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '不存在' in resp['message']

    def test_copy_legacy_case_without_algorithm_400_no_new_case(self):
        """存量 algorithm_type=None 旧用例 copy 走创建守卫，不产生无算法新用例。"""
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('legacy', algorithm_type=None))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.copy('legacy')
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'algorithm_type' in resp['message']
        assert '补充算法关联' in resp['message']
        assert repo.created_payload is None, '不得落库无算法的新用例'

    def test_copy_unknown_algorithm_400(self, algorithm_defs):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('bad', algorithm_type='bogus'))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.copy('bad')
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'algorithm_type' in resp['message'] and '不存在' in resp['message']
        assert repo.created_payload is None

    def test_copy_valid_algorithm_succeeds(self, algorithm_defs):
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('c1', algorithm_type='asr'))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.copy('c1')
        assert resp['success'] is True, resp
        assert repo.created_payload['algorithm_type'] == 'asr'

    def test_copy_legacy_case_algorithm_table_missing_fail_open(self):
        """算法表缺失（最小化单测环境）fail-open：存量有效 algorithm_type 可复制。"""
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('c1', algorithm_type='asr'))
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.copy('c1')
        assert resp['success'] is True, resp
        assert repo.created_payload['algorithm_type'] == 'asr'

    def test_copy_algorithm_check_unavailable_503(self, monkeypatch):
        """算法存在性校验连接失败：copy 返回 503 且不落库。"""
        import shared.models.database as db_mod
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        repo = _TestCaseRepoStub(_FakeTC('c1', algorithm_type='asr'))
        svc = TestCaseCrudService()
        svc.repo = repo
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError('connection refused: algorithm db down')))
        resp = svc.copy('c1')
        assert resp['success'] is False and resp['code'] == 503, resp
        assert '算法存在性校验暂不可用' in resp['message']
        assert repo.created_payload is None

    def test_import_build_payload_row_overrides_default(self):
        from api_gateway.application.services.testcase.testcase_import_service import (
            TestCaseImportService,
        )
        cfg = {'rounds': [{'round_number': 1, 'audios': [], 'evaluation': {}}]}
        row = {'name': '行内算法', 'config': cfg, 'algorithm_type': 'tts'}
        payload = TestCaseImportService._build_case_payload(
            row, None, default_algorithm_type='asr')
        assert payload['algorithm_type'] == 'tts'

        row2 = {'name': '默认算法', 'config': cfg}
        payload2 = TestCaseImportService._build_case_payload(
            row2, None, default_algorithm_type='asr')
        assert payload2['algorithm_type'] == 'asr'

    def test_import_create_rows_uses_default_and_reports_missing(self, monkeypatch):
        from api_gateway.application.services.testcase.testcase_import_service import (
            TestCaseImportService,
        )
        persisted = []
        monkeypatch.setattr(TestCaseImportService, '_validate_imported_case',
                            staticmethod(lambda *a, **k: None))
        monkeypatch.setattr(TestCaseImportService, '_resolve_or_create_group',
                            staticmethod(lambda case_data: {'id': 'g1'}))
        monkeypatch.setattr(TestCaseImportService, '_find_existing_case',
                            staticmethod(lambda case_data, group=None: (None, None)))
        monkeypatch.setattr(TestCaseImportService, '_build_case_payload',
                            staticmethod(lambda case_data, group: {
                                'name': case_data['name'],
                                'algorithm_type': case_data.get('algorithm_type'),
                            }))
        monkeypatch.setattr(TestCaseImportService, '_persist_case',
                            staticmethod(lambda payload, existing, strategy, group:
                                         persisted.append(payload) or 'id-1'))
        monkeypatch.setattr(TestCaseImportService, '_restore_reference_params',
                            staticmethod(lambda *a, **k: None))

        rows = [{'name': '用默认', 'config': {}}]
        imported, _, _, _, errors = TestCaseImportService._create_cases_from_rows(
            rows, default_algorithm_type='asr')
        assert errors == [] and imported == 1
        assert persisted[0]['algorithm_type'] == 'asr'

        # 行级与 default 都缺失 → 行级错误且不落库
        persisted.clear()
        imported2, _, skipped2, _, errors2 = TestCaseImportService._create_cases_from_rows(
            [{'name': '缺算法', 'config': {}}])
        assert imported2 == 0 and skipped2 == 0 and persisted == []
        assert errors2 and 'algorithm_type' in errors2[0]

    def test_import_cases_missing_or_invalid_default_400(self, monkeypatch, algorithm_defs):
        from api_gateway.application.services.testcase.testcase_import_service import (
            TestCaseImportService,
        )
        from api_gateway.infrastructure.request_adapter import set_current_request
        captured = {}
        monkeypatch.setattr(
            TestCaseImportService, '_parse_import_file',
            staticmethod(lambda file: ([{'name': 'x', 'group': 'g'}], None, None)))
        monkeypatch.setattr(TestCaseImportService, '_validate_import_data',
                            staticmethod(lambda rows: None))
        monkeypatch.setattr(
            TestCaseImportService, '_create_cases_from_rows',
            staticmethod(lambda rows, *a, **k: (
                captured.update(default=k.get('default_algorithm_type')) or
                (1, 0, 0, 0, []))))

        upload = _FakeUpload('cases.json', b'{}')
        set_current_request(_fake_request(form={}, files={'file': upload}))
        try:
            payload, code = TestCaseImportService.import_cases()
        finally:
            set_current_request(None)
        assert code == 400 and payload['success'] is False, payload
        assert 'algorithm_type' in payload['message']

        # 不存在的 default_algorithm_type → 400
        set_current_request(_fake_request(
            form={'default_algorithm_type': 'bogus'}, files={'file': upload}))
        try:
            payload, code = TestCaseImportService.import_cases()
        finally:
            set_current_request(None)
        assert code == 400 and payload['success'] is False, payload
        assert '不存在' in payload['message']

        # 合法 default → 传入 _create_cases_from_rows 并成功
        set_current_request(_fake_request(
            form={'default_algorithm_type': 'asr'}, files={'file': upload}))
        try:
            payload, code = TestCaseImportService.import_cases()
        finally:
            set_current_request(None)
        assert code == 200, payload
        assert captured['default'] == 'asr'


# ======================================================================
# P1：音频 URL 导入 algorithm_type
# ======================================================================

class _AudioRepoStub:
    def __init__(self):
        self.relations = []
        self.created = []
        self.committed = False

    def create_audio(self, meta):
        self.created.append(meta)
        return SimpleNamespace(id=5, name='url_audio')

    def create_audio_algorithm_relation(self, audio_id, item):
        self.relations.append((audio_id, item))

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


class TestAudioUrlImportAlgorithmGuard:

    def test_schema_requires_algorithm_type(self):
        from pydantic import ValidationError
        from api_gateway.schemas.audio import URLImportRequest
        with pytest.raises(ValidationError, match='algorithm_type'):
            URLImportRequest.model_validate({'url': 'https://example.com/a.wav'})
        req = URLImportRequest.model_validate(
            {'url': 'https://example.com/a.wav', 'algorithm_type': ' asr '})
        assert req.algorithm_type == 'asr'

    def test_mixin_missing_algorithm_type_400_without_network(self, monkeypatch):
        import requests
        from audio_service.application.services.audio_upload.service import (
            AudioUploadService,
        )
        repo = _AudioRepoStub()
        svc = AudioUploadService.__new__(AudioUploadService)
        svc.repo = repo
        called = []
        monkeypatch.setattr(requests, 'get', lambda *a, **k: called.append(1))
        resp = svc.url_import({'url': 'https://example.com/a.wav'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'algorithm_type' in resp['message']
        assert called == [] and repo.relations == []

    def test_mixin_rejects_unknown_algorithm_type(self, algorithm_defs, monkeypatch):
        import requests
        from audio_service.application.services.audio_upload.service import (
            AudioUploadService,
        )
        repo = _AudioRepoStub()
        svc = AudioUploadService.__new__(AudioUploadService)
        svc.repo = repo
        called = []
        monkeypatch.setattr(requests, 'get', lambda *a, **k: called.append(1))
        resp = svc.url_import({'url': 'https://example.com/a.wav', 'algorithm_type': 'bogus'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '不存在' in resp['message']
        assert called == []

    def test_mixin_valid_creates_algorithm_relation(self, algorithm_defs, monkeypatch):
        import requests
        from audio_service.application.services.audio_upload.service import (
            AudioUploadService,
        )
        repo = _AudioRepoStub()
        svc = AudioUploadService.__new__(AudioUploadService)
        svc.repo = repo
        svc._save_audio = lambda file, *a, **k: {'name': 'url_audio', 'file_path': 'x'}
        response = SimpleNamespace(status_code=200, content=b'RIFF-fake')
        monkeypatch.setattr(requests, 'get', lambda *a, **k: response)
        resp = svc.url_import({'url': 'https://example.com/a.wav', 'algorithm_type': 'asr'})
        assert resp['success'] is True, resp
        assert len(repo.relations) == 1
        audio_id, rel = repo.relations[0]
        assert audio_id == 5
        assert rel['algorithm_type'] == 'asr' and rel['is_primary'] is True
        assert rel['weight'] == 1.0


# ======================================================================
# P1/P3：评估主维度关联算法 + 维度导入权重/缺省算法/update_existing
# ======================================================================

def _fake_dimension_service(dimension=None, relations=None):
    from evaluation_service.application.commands.evaluation_command_service import (
        EvaluationCommandService,
    )
    repo = MagicMock()
    repo.max_main_sort_order.return_value = 0
    repo.max_sub_sort_order.return_value = 0
    dim = dimension or SimpleNamespace(id=101, api_settings=None)
    repo.create_dimension.return_value = dim
    repo.get_dimension.return_value = dim
    repo.list_relations_by_dimension.return_value = relations or []
    return EvaluationCommandService(repo=repo), repo


class TestEvaluationDimensionGuard:

    def test_create_main_missing_associated_400(self):
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({'name': '主维度', 'type': 'auto', 'result_type': 1,
                                     'dimension_type': 'main'})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'associated_algorithms' in resp['message']
        repo.create_dimension.assert_not_called()

    def test_create_main_empty_associated_400(self):
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({'name': '主维度', 'type': 'auto', 'result_type': 1,
                                     'dimension_type': 'main',
                                     'associated_algorithms': []})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'associated_algorithms' in resp['message']
        assert '不能为空' in resp['message']
        repo.create_dimension.assert_not_called()

    def test_create_main_unknown_associated_400(self, algorithm_defs):
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({
            'name': '主维度', 'type': 'auto', 'result_type': 1,
            'dimension_type': 'main',
            'associated_algorithms': [{'algorithm_type': 'bogus', 'is_default': True}],
        })
        assert resp['success'] is False and resp['code'] == 400, resp
        assert '不存在' in resp['message']
        repo.create_dimension.assert_not_called()

    def test_create_main_valid_succeeds(self, algorithm_defs):
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({
            'name': '主维度', 'type': 'auto', 'result_type': 1,
            'dimension_type': 'main',
            'associated_algorithms': [{'algorithm_type': 'asr', 'is_default': True}],
        })
        assert resp['success'] is True, resp
        repo.sync_relations.assert_called_once()
        relations = repo.sync_relations.call_args[0][1]
        assert relations[0]['algorithm_type'] == 'asr'

    def test_create_sub_without_associated_allowed(self):
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({
            'name': '子维度', 'type': 'auto', 'result_type': 1,
            'dimension_type': 'sub', 'parent_dimension_id': 9,
        })
        assert resp['success'] is True, resp

    def test_update_main_explicit_empty_400_and_omitted_allowed(self):
        existing = SimpleNamespace(
            id=101, deleted=False, visibility='shared',
            created_by_user_id=None, dimension_type='main', api_settings=None)
        svc, repo = _fake_dimension_service(dimension=existing)
        resp = svc.update_dimension(101, {
            'name': '主维度', 'associated_algorithms': []})
        assert resp['success'] is False and resp['code'] == 400, resp
        assert 'associated_algorithms' in resp['message']
        repo.sync_relations.assert_not_called()

        # 未携带关联算法字段的更新不强制（兼容存量/其它字段更新）
        resp2 = svc.update_dimension(101, {'name': '只改名'})
        assert resp2['success'] is True, resp2


class _EvalImportAclStub:
    def __init__(self, dimensions=None):
        self._next_id = 900
        self.dimensions = list(dimensions or [])
        self.created = []
        self.updated = []

    def list_dimensions(self, **kwargs):
        search = kwargs.get('search') or ''
        items = [d for d in self.dimensions
                 if not search or d.get('name') == search]
        return {'success': True, 'message': '',
                'data': {'items': items, 'total': len(items),
                         'page': kwargs.get('page', 1),
                         'per_page': kwargs.get('per_page', 10)}}

    def get_dimension(self, dim_id):
        for d in self.dimensions:
            if d.get('id') == dim_id:
                return {'success': True, 'message': '', 'data': d}
        return {'success': False, 'message': '未找到评估维度', 'code': 404}

    def create_dimension(self, data):
        self._next_id += 1
        self.created.append(data)
        self.dimensions.append({'id': self._next_id, **data})
        return {'success': True, 'message': '评分维度创建成功',
                'data': {'id': self._next_id}}

    def update_dimension(self, dim_id, data):
        self.updated.append((dim_id, data))
        return {'success': True, 'message': '评分维度更新成功'}


class TestEvaluationDimensionImportReviewFixes:

    def _run_import(self, monkeypatch, acl, rows, form):
        import pandas as pd
        import api_gateway.application.services.evaluation.evaluation_command_service as mod
        from api_gateway.infrastructure.request_adapter import set_current_request

        monkeypatch.setattr(mod, '_evaluation_acl', acl)
        monkeypatch.setattr(pd, 'read_json', lambda *a, **k: pd.DataFrame(rows))
        upload = _FakeUpload('dims.json', b'[]')
        set_current_request(_fake_request(form=form, files={'file': upload}))
        try:
            return mod.EvaluationCommandService.import_from_file()
        finally:
            set_current_request(None)

    def test_import_missing_row_and_default_algorithm_400(self, monkeypatch):
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '主维度W', '维度类型': '主', '权重': 5}],
            {'update_existing': 'false'})
        assert code == 400 and payload['success'] is False, payload
        assert 'algorithm_type' in payload['message']
        assert 'default_algorithm_type' in payload['message']
        assert '第1行' in payload['message']
        assert acl.created == []

    def test_import_row_algorithm_without_default_succeeds(self, monkeypatch, algorithm_defs):
        """行内 algorithm_type 优先：请求不带 default 也能导入。"""
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '行内算法主维度', '维度类型': '主', '权重': 5,
              'algorithm_type': 'asr'}],
            {'update_existing': 'false'})
        assert code == 200, payload
        assert len(acl.created) == 1
        assert acl.created[0]['associated_algorithms'] == [{
            'algorithm_type': 'asr', 'is_default': True, 'weight': 1.0}]

    def test_import_row_algorithm_overrides_default(self, monkeypatch, algorithm_defs):
        """同一批：行内有值优先于 default；行内缺失回落 default。"""
        from shared.models.database import get_db_session, remove_db_session
        from algorithm_service.infrastructure.persistence.models import AlgorithmDefinition
        session = get_db_session()
        try:
            session.add(AlgorithmDefinition(
                type='tts', name='TTS', status='online', deleted=False))
            session.commit()
        finally:
            remove_db_session()
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '行内覆盖主维度', '维度类型': '主', '权重': 5,
              'algorithm_type': 'tts'},
             {'名称': '回落默认主维度', '维度类型': '主', '权重': 6}],
            {'update_existing': 'false', 'default_algorithm_type': 'asr'})
        assert code == 200, payload
        assert len(acl.created) == 2
        assert acl.created[0]['associated_algorithms'][0]['algorithm_type'] == 'tts'
        assert acl.created[1]['associated_algorithms'][0]['algorithm_type'] == 'asr'

    def test_import_row_missing_algorithm_without_default_400_row_error(
            self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '第一行有算法', '维度类型': '主', 'algorithm_type': 'asr'},
             {'名称': '第二行缺算法', '维度类型': '主'}],
            {'update_existing': 'false'})
        assert code == 400 and payload['success'] is False, payload
        assert '第2行' in payload['message']
        assert 'algorithm_type' in payload['message']
        assert 'default_algorithm_type' in payload['message']

    def test_import_row_unknown_algorithm_with_valid_default_400(
            self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '行内非法算法', '维度类型': '主',
              'algorithm_type': 'bogus'}],
            {'update_existing': 'false', 'default_algorithm_type': 'asr'})
        assert code == 400 and payload['success'] is False, payload
        assert '第1行' in payload['message'] and '不存在' in payload['message']
        assert acl.created == []

    def test_import_invalid_default_algorithm_400(self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '主维度W', '维度类型': '主', '权重': 5}],
            {'update_existing': 'false', 'default_algorithm_type': 'bogus'})
        assert code == 400 and payload['success'] is False, payload
        assert '不存在' in payload['message']
        assert acl.created == []

    def test_import_invalid_default_400_even_with_valid_row(
            self, monkeypatch, algorithm_defs):
        """请求显式携带 default 且不存在：即便行内有值仍按请求级 400。"""
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '行内有效算法', '维度类型': '主',
              'algorithm_type': 'asr'}],
            {'update_existing': 'false', 'default_algorithm_type': 'bogus'})
        assert code == 400 and payload['success'] is False, payload
        assert 'default_algorithm_type' in payload['message']
        assert '不存在' in payload['message']
        assert acl.created == []

    def test_import_algorithm_check_error_maps_503(self, monkeypatch):
        import shared.models.database as db_mod
        acl = _EvalImportAclStub()
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError('connection refused: algorithm db down')))
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '主维度W', '维度类型': '主', '权重': 5}],
            {'update_existing': 'false', 'default_algorithm_type': 'asr'})
        assert code == 503 and payload['success'] is False, payload
        assert '算法存在性校验暂不可用' in payload['message']
        assert acl.created == []

    def test_import_weight_is_dimension_weight_and_association_weight_default(
            self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub()
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '主维度W', '维度类型': '主', '权重': 77},
             {'名称': '子维度W', '维度类型': '子', '所属主维度': '主维度W', '权重': 33}],
            {'update_existing': 'false', 'default_algorithm_type': 'asr'})
        assert code == 200, payload
        main_payload = acl.created[0]
        sub_payload = acl.created[1]
        # 维度自身权重写入 weight；算法关联关系权重固定 1.0
        assert main_payload['weight'] == 77
        assert main_payload['associated_algorithms'] == [{
            'algorithm_type': 'asr', 'is_default': True, 'weight': 1.0}]
        assert sub_payload['weight'] == 33
        assert 'associated_algorithms' not in sub_payload

    def test_import_update_existing_main_adds_association(
            self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub(dimensions=[
            {'id': 7, 'name': '已有主维度', 'dimension_type': 'main',
             'parent_dimension_id': None, 'associated_algorithms': []}])
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '已有主维度', '维度类型': '主', '权重': 12}],
            {'update_existing': 'true', 'default_algorithm_type': 'asr'})
        assert code == 200, payload
        assert acl.updated, 'update_existing 应触发更新'
        dim_id, upd = acl.updated[0]
        assert dim_id == 7
        assert upd['weight'] == 12
        assert upd['associated_algorithms'] == [{
            'algorithm_type': 'asr', 'is_default': True, 'weight': 1.0}]

    def test_import_update_existing_preserves_existing_associations(
            self, monkeypatch, algorithm_defs):
        acl = _EvalImportAclStub(dimensions=[
            {'id': 8, 'name': '多算法主维度', 'dimension_type': 'main',
             'parent_dimension_id': None,
             'associated_algorithms': [
                 {'algorithm_type': 'tts', 'is_default': True, 'weight': 2.0}]}])
        payload, code = self._run_import(
            monkeypatch, acl,
            [{'名称': '多算法主维度', '维度类型': '主', '权重': 5}],
            {'update_existing': 'true', 'default_algorithm_type': 'asr'})
        assert code == 200, payload
        _, upd = acl.updated[0]
        rels = upd['associated_algorithms']
        assert [r['algorithm_type'] for r in rels] == ['tts', 'asr']
        assert rels[0]['is_default'] is True and rels[0]['weight'] == 2.0
        assert rels[1]['is_default'] is False and rels[1]['weight'] == 1.0


# ======================================================================
# P3 收尾：算法存在性 fail-open 收窄（仅表缺失/空表）+ 调用方 503 映射
# ======================================================================

class TestAlgorithmExistenceFailClosed:

    def test_table_missing_fail_open_returns_none(self):
        _drop_algorithm_table()
        assert algorithm_definition_exists('asr') is None
        assert validate_algorithm_type_exists('asr', 'algorithm_type', '测试') is None
        assert validate_algorithm_types_exist(
            ['asr'], 'supported_algorithms', '测试') == (['asr'], None)

    def test_empty_table_fail_open_returns_none(self):
        from shared.models.database import Base
        from algorithm_service.infrastructure.persistence.models import (
            AlgorithmDefinition,
        )
        Base.metadata.create_all(
            bind=_engine(), tables=[AlgorithmDefinition.__table__])
        assert algorithm_definition_exists('asr') is None

    def test_seeded_table_strict_known_and_unknown(self, algorithm_defs):
        assert algorithm_definition_exists('asr') is True
        assert algorithm_definition_exists('bogus') is False
        assert validate_algorithm_type_exists('asr', 'algorithm_type', '测试') is None
        err = validate_algorithm_type_exists('bogus', 'algorithm_type', '测试')
        assert err and '不存在' in err

    def test_connection_error_raises_clear_error_and_logs_original(
            self, monkeypatch, caplog):
        import shared.models.database as db_mod

        def _boom(*a, **k):
            raise RuntimeError('connection refused: algorithm db down')

        monkeypatch.setattr(db_mod, 'get_engine', _boom)
        with caplog.at_level(logging.ERROR,
                             logger='shared.utils.algorithm_association'):
            with pytest.raises(AlgorithmExistenceCheckError) as exc_info:
                algorithm_definition_exists('asr')
        assert '算法存在性校验暂不可用' in str(exc_info.value)
        assert exc_info.value.code == 503
        assert exc_info.value.cause is not None
        assert 'connection refused: algorithm db down' in caplog.text

        with pytest.raises(AlgorithmExistenceCheckError):
            validate_algorithm_type_exists('asr', 'algorithm_type', '测试')
        with pytest.raises(AlgorithmExistenceCheckError):
            validate_algorithm_types_exist(['asr'], 'supported_algorithms', '测试')

    def test_connection_error_mentioning_table_name_still_raises(self, monkeypatch):
        """异常文案含表名但属连接异常（非表缺失）时必须报错而非 fail-open。"""
        from sqlalchemy.exc import OperationalError
        import shared.models.database as db_mod

        class _FakeEngine:
            def connect(self):
                raise OperationalError(
                    'SELECT 1 FROM algorithm_definitions', {},
                    Exception('server closed the connection unexpectedly'))

        monkeypatch.setattr(db_mod, 'get_engine', lambda: _FakeEngine())
        with pytest.raises(AlgorithmExistenceCheckError):
            algorithm_definition_exists('asr')

    def test_column_missing_with_table_name_does_not_fail_open(self, monkeypatch):
        """列缺失等其它错误即使文案含表名 + does not exist 也不能误判 fail-open。"""
        from sqlalchemy.exc import OperationalError
        import shared.models.database as db_mod

        class _FakeEngine:
            def connect(self):
                raise OperationalError(
                    'SELECT 1 FROM algorithm_definitions WHERE missing_col = 1', {},
                    Exception('column "missing_col" does not exist\n'
                              'LINE 1: SELECT 1 FROM algorithm_definitions'))

        monkeypatch.setattr(db_mod, 'get_engine', lambda: _FakeEngine())
        with pytest.raises(AlgorithmExistenceCheckError):
            algorithm_definition_exists('asr')

    def test_table_missing_driver_variants_fail_open(self, monkeypatch):
        """SQLite / PostgreSQL / MySQL / UndefinedTable 表缺失仍 fail-open 返回 None。"""
        from sqlalchemy.exc import OperationalError, ProgrammingError
        import shared.models.database as db_mod

        class UndefinedTable(Exception):
            pass

        def _raise(exc):
            class _FakeEngine:
                def connect(self):
                    raise exc
            return _FakeEngine()

        cases = [
            OperationalError(
                'SELECT 1 FROM algorithm_definitions', {},
                Exception('no such table: algorithm_definitions')),
            ProgrammingError(
                'SELECT 1 FROM algorithm_definitions', {},
                Exception('relation "algorithm_definitions" does not exist')),
            OperationalError(
                'SELECT 1 FROM algorithm_definitions', {},
                Exception("(1146, \"Table 'intelligent_audio_test.algorithm_definitions' doesn't exist\")")),
            UndefinedTable('algorithm_definitions missing'),
        ]
        for exc in cases:
            monkeypatch.setattr(db_mod, 'get_engine', lambda exc=exc: _raise(exc))
            assert algorithm_definition_exists('asr') is None, repr(exc)

    def test_gateway_device_create_maps_db_error_to_503(self, monkeypatch):
        from api_gateway.application.services.device import device_command_service as mod
        from api_gateway.infrastructure.request_adapter import set_current_request
        import shared.models.database as db_mod
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        calls = []
        old_acl = mod._device_acl
        mod._device_acl = SimpleNamespace(
            create=lambda data: calls.append(data) or {'success': True, 'data': {'id': 1}})
        set_current_request(_fake_request(
            json_body=_device_create_payload(supported_algorithms=['asr'])))
        try:
            payload, http_code = mod.DeviceCommandService.create()
        finally:
            mod._device_acl = old_acl
            set_current_request(None)
        assert http_code == 503 and payload['success'] is False, payload
        assert '算法存在性校验暂不可用' in payload['message']
        assert calls == []

    def test_device_service_create_maps_db_error_to_503(self, monkeypatch):
        from device_service.application.commands import device_command_service as mod
        import shared.models.database as db_mod
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        repo = _DeviceRepoStub()
        svc = mod.DeviceCommandService(repo=repo)
        resp = svc.create(_device_create_payload(supported_algorithms=['asr']))
        assert resp['success'] is False and resp['code'] == 503, resp
        assert '算法存在性校验暂不可用' in resp['message']
        assert repo.created == []

    def test_gateway_testcase_create_maps_db_error_to_503(self, monkeypatch):
        from api_gateway.application.services.testcase import testcase_command_service as mod
        from api_gateway.infrastructure.request_adapter import set_current_request
        import shared.models.database as db_mod
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        calls = []
        old_acl = mod._testcase_acl
        mod._testcase_acl = SimpleNamespace(
            create=lambda data: calls.append(data) or {'success': True, 'data': {'id': 'x'}})
        set_current_request(_fake_request(json_body={
            'name': 'c', 'group_id': 'g', 'algorithm_type': 'asr'}))
        try:
            payload, http_code = mod.TestCaseCommandService.create()
        finally:
            mod._testcase_acl = old_acl
            set_current_request(None)
        assert http_code == 503 and payload['success'] is False, payload
        assert '算法存在性校验暂不可用' in payload['message']
        assert calls == []

    def test_task_service_testcase_create_and_update_map_db_error_to_503(
            self, monkeypatch):
        import shared.models.database as db_mod
        from task_service.application.testcase.testcase_crud_service import (
            TestCaseCrudService,
        )
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        repo = _TestCaseRepoStub()
        svc = TestCaseCrudService()
        svc.repo = repo
        resp = svc.create({'name': '用例', 'group_id': 'g1',
                           'config': {'rounds': []}, 'algorithm_type': 'asr'})
        assert resp['success'] is False and resp['code'] == 503, resp
        assert '算法存在性校验暂不可用' in resp['message']
        assert repo.created_payload is None

        repo2 = _TestCaseRepoStub(_FakeTC('c1'))
        svc2 = TestCaseCrudService()
        svc2.repo = repo2
        resp2 = svc2.update('c1', {'algorithm_type': 'asr'})
        assert resp2['success'] is False and resp2['code'] == 503, resp2
        assert '算法存在性校验暂不可用' in resp2['message']

    def test_audio_url_import_paths_map_db_error_to_503(self, monkeypatch):
        import requests
        import shared.models.database as db_mod
        from api_gateway.application.services.audio import audio_upload_service as gw_mod
        from api_gateway.infrastructure.request_adapter import set_current_request
        from audio_service.application.services.audio_upload.service import (
            AudioUploadService,
        )
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        called = []
        monkeypatch.setattr(requests, 'get', lambda *a, **k: called.append(1))

        repo = _AudioRepoStub()
        svc = AudioUploadService.__new__(AudioUploadService)
        svc.repo = repo
        resp = svc.url_import({'url': 'https://example.com/a.wav', 'algorithm_type': 'asr'})
        assert resp['success'] is False and resp['code'] == 503, resp
        assert '算法存在性校验暂不可用' in resp['message']
        assert called == [] and repo.relations == []

        set_current_request(_fake_request(json_body={
            'url': 'https://example.com/a.wav', 'algorithm_type': 'asr'}))
        try:
            payload, http_code = gw_mod.AudioUploadService.url_import()
        finally:
            set_current_request(None)
        assert http_code == 503 and payload['success'] is False, payload
        assert '算法存在性校验暂不可用' in payload['message']
        assert called == []

    def test_evaluation_dimension_service_maps_db_error_to_503(self, monkeypatch):
        import shared.models.database as db_mod
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        svc, repo = _fake_dimension_service()
        resp = svc.create_dimension({
            'name': '主维度', 'type': 'auto', 'result_type': 1,
            'dimension_type': 'main',
            'associated_algorithms': [{'algorithm_type': 'asr', 'is_default': True}],
        })
        assert resp['success'] is False and resp['code'] == 503, resp
        assert '算法存在性校验暂不可用' in resp['message']
        repo.create_dimension.assert_not_called()

        existing = SimpleNamespace(
            id=101, deleted=False, visibility='shared',
            created_by_user_id=None, dimension_type='main', api_settings=None)
        svc2, repo2 = _fake_dimension_service(dimension=existing)
        resp2 = svc2.update_dimension(101, {
            'name': '主维度',
            'associated_algorithms': [{'algorithm_type': 'asr', 'is_default': True}]})
        assert resp2['success'] is False and resp2['code'] == 503, resp2
        assert '算法存在性校验暂不可用' in resp2['message']
        repo2.sync_relations.assert_not_called()

    def test_testcase_import_maps_db_error_to_503(self, monkeypatch, algorithm_defs):
        from api_gateway.application.services.testcase.testcase_import_service import (
            TestCaseImportService,
        )
        from api_gateway.infrastructure.request_adapter import set_current_request
        import shared.models.database as db_mod
        monkeypatch.setattr(
            db_mod, 'get_engine',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db down')))
        monkeypatch.setattr(
            TestCaseImportService, '_parse_import_file',
            staticmethod(lambda file: ([{'name': 'x', 'group': 'g'}], None, None)))
        monkeypatch.setattr(TestCaseImportService, '_validate_import_data',
                            staticmethod(lambda rows: None))
        upload = _FakeUpload('cases.json', b'{}')
        set_current_request(_fake_request(
            form={'default_algorithm_type': 'asr'}, files={'file': upload}))
        try:
            payload, code = TestCaseImportService.import_cases()
        finally:
            set_current_request(None)
        assert code == 503 and payload['success'] is False, payload
        assert '算法存在性校验暂不可用' in payload['message']
