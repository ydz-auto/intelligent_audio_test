# -*- coding: utf-8 -*-
"""用例版本化单测：隐性审计修订 + 显式版本（日期时间命名精确到分钟）+ 任务快照锁定。"""
import os
import re

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from shared.models.database import (
    Base, init_db, get_engine, get_db_session, remove_db_session,
)

_CASE_ID = 'ver-case-001'
_CASE_ID2 = 'ver-case-002'


@pytest.fixture(scope='module')
def db():
    from task_service.infrastructure.persistence.models import (
        Task, TaskCase, TestCase, TestCaseGroup, TestCaseRevision, TestCaseVersion,
        TestCaseTag, Tag, TaskDevice, TaskAPI,
    )
    init_db(pool_size=2)
    Base.metadata.create_all(
        bind=get_engine(),
        tables=[
            TestCase.__table__, TestCaseGroup.__table__, Tag.__table__,
            TestCaseTag.__table__, TestCaseRevision.__table__, TestCaseVersion.__table__,
            Task.__table__, TaskCase.__table__, TaskDevice.__table__, TaskAPI.__table__,
        ],
    )
    yield
    remove_db_session()


def _cleanup(*case_ids):
    from task_service.infrastructure.persistence.models import (
        TestCase, TestCaseRevision, TestCaseVersion, TestCaseTag,
    )
    session = get_db_session()
    try:
        for cid in case_ids:
            session.query(TestCaseTag).filter(TestCaseTag.test_case_id == cid).delete(synchronize_session=False)
            session.query(TestCaseRevision).filter(TestCaseRevision.test_case_id == cid).delete(synchronize_session=False)
            session.query(TestCaseVersion).filter(TestCaseVersion.test_case_id == cid).delete(synchronize_session=False)
            session.query(TestCase).filter(TestCase.id == cid).delete(synchronize_session=False)
        session.commit()
    finally:
        remove_db_session()


def _seed_case(case_id=_CASE_ID, name='版本化用例', config=None):
    from task_service.infrastructure.persistence.models import TestCase
    _cleanup(case_id)
    session = get_db_session()
    try:
        tc = TestCase(
            id=case_id,
            name=name,
            description='desc',
            group_id=None,
            config=config or {'rounds': [{'round_number': 1, 'audios': []}]},
            algorithm_type='asr',
            current_revision_no=0,
        )
        session.add(tc)
        session.commit()
    finally:
        remove_db_session()


def test_implicit_revision_and_explicit_version_decoupled(db):
    from task_service.application.testcase.testcase_version_service import (
        testcase_version_service as svc,
    )
    from task_service.infrastructure.persistence.models import TestCase
    from task_service.infrastructure.persistence.testcase_repository import testcase_repository

    _seed_case()
    try:
        session = get_db_session()
        tc = session.get(TestCase, _CASE_ID)
        svc.ensure_baseline(tc, with_version=True)
        session.commit()
        base_versions = svc.list_versions(_CASE_ID)['data']
        assert base_versions['total'] == 1
        assert re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}', base_versions['items'][0]['version_name'])
        assert svc.list_revisions(_CASE_ID)['data']['total'] == 1

        # 小修小改：只追加隐性修订，不生成显式版本
        tc = testcase_repository.get_testcase(_CASE_ID)
        tc.name = '版本化用例-小修'
        tc.config = {'rounds': [{'round_number': 1, 'audios': [], 'note': 'x'}]}
        session = get_db_session()
        session.commit()
        svc.record_revision(tc, change_type='update', change_source='test', change_note='改个描述')
        session.commit()
        assert svc.list_revisions(_CASE_ID)['data']['total'] == 2
        assert svc.list_versions(_CASE_ID)['data']['total'] == 1
        latest_rev = svc.list_revisions(_CASE_ID)['data']['items'][0]
        assert latest_rev['revision_no'] == 2
        assert latest_rev['change_note'] == '改个描述'

        # 相同内容重复保存不产生重复修订
        tc = testcase_repository.get_testcase(_CASE_ID)
        assert svc.record_revision(tc, change_type='update') is None
        assert svc.list_revisions(_CASE_ID)['data']['total'] == 2

        # 用户主动生成显式版本
        created = svc.create_version(_CASE_ID, note='正式版')
        assert created['success'] is True
        vname = created['data']['version_name']
        assert re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}', vname)
        versions = svc.list_versions(_CASE_ID)['data']
        assert versions['total'] == 2
        assert versions['current_version_name'] == vname
        assert versions['has_unversioned_changes'] is False
    finally:
        _cleanup(_CASE_ID)


def test_version_name_unique_same_minute_and_diff_and_rollback(db):
    from task_service.application.testcase.testcase_version_service import (
        testcase_version_service as svc,
        format_version_name,
    )
    from task_service.infrastructure.persistence.models import TestCase
    from task_service.infrastructure.persistence.testcase_repository import testcase_repository

    _seed_case(_CASE_ID2, name='回滚用例', config={'rounds': [{'round_number': 1, 'audios': [], 'k': 1}]})
    try:
        session = get_db_session()
        tc = session.get(TestCase, _CASE_ID2)
        svc.ensure_baseline(tc, with_version=True)
        session.commit()
        first_name = svc.list_versions(_CASE_ID2)['data']['items'][0]['version_name']

        # 修改内容并生成第二个版本（同一分钟重名时自动加序号）
        tc = testcase_repository.get_testcase(_CASE_ID2)
        tc.name = '回滚用例-v2'
        tc.config = {'rounds': [{'round_number': 1, 'audios': [], 'k': 2}]}
        session = get_db_session()
        session.commit()
        svc.record_revision(tc, change_type='update', change_source='test')
        session.commit()
        second = svc.create_version(_CASE_ID2, note='改配置')['data']
        assert second['version_name'].startswith(format_version_name()[:16])
        if second['version_name'] == first_name:
            assert second['version_name'].endswith(' (2)')

        # 版本对比：白名单字段差异含 name / config.rounds.0.k
        diff = svc.diff_versions(_CASE_ID2, first_name, second['version_name'])['data']
        paths = {c['path'] for c in diff['changes']}
        assert 'name' in paths
        assert 'config.rounds.0.k' in paths
        assert diff['has_changes'] is True

        # 回滚到第一个版本：工作副本恢复，仍只追加修订（不自动生成显式版本）
        rb = svc.rollback(_CASE_ID2, first_name, note='回滚')
        assert rb['success'] is True
        tc = testcase_repository.get_testcase(_CASE_ID2)
        assert tc.name == '回滚用例'
        assert tc.config['rounds'][0]['k'] == 1
        versions_after = svc.list_versions(_CASE_ID2)['data']
        assert versions_after['total'] == 2
        assert versions_after['has_unversioned_changes'] is True
        revisions = svc.list_revisions(_CASE_ID2)['data']['items']
        assert revisions[0]['change_type'] == 'rollback'

        # 回滚并同时生成新版本
        rb2 = svc.rollback(_CASE_ID2, second['version_name'], note='再回滚', create_version=True)
        assert rb2['data']['version'] is not None
        assert svc.list_versions(_CASE_ID2)['data']['total'] == 3
    finally:
        _cleanup(_CASE_ID2)


def test_task_creation_freezes_case_snapshot(db):
    from task_service.infrastructure.persistence.task_repository import task_repository
    from task_service.infrastructure.persistence.models import TestCase
    from task_service.application.testcase.testcase_version_service import (
        testcase_version_service as svc,
    )
    from task_service.infrastructure.persistence.testcase_repository import testcase_repository

    _seed_case(_CASE_ID2, name='锁定用例', config={'rounds': [{'round_number': 1, 'audios': []}]})
    try:
        session = get_db_session()
        tc = session.get(TestCase, _CASE_ID2)
        svc.ensure_baseline(tc, with_version=True)
        session.commit()

        task_id = task_repository.create_task_with_relations(
            name='版本锁定任务', description='', config=None, algorithm_type=None,
            algorithm_params=None, case_ids=[_CASE_ID2], device_ids=[], api_ids=[],
            created_by=None,
            case_devices=[{'case_id': _CASE_ID2, 'device_type': 'http_api', 'device_id': '1'}],
        )
        rows = task_repository.get_task_case_dicts(task_id, [_CASE_ID2])
        assert len(rows) == 1
        row = rows[0]
        assert row['case_snapshot']['name'] == '锁定用例'
        assert row['case_version_name'] == svc.list_versions(_CASE_ID2)['data']['current_version_name']
        assert row['case_revision_no'] == 1

        # 建任务后修改用例：任务锁定快照不变
        tc = testcase_repository.get_testcase(_CASE_ID2)
        tc.name = '锁定用例-被修改'
        session = get_db_session()
        session.commit()
        frozen = task_repository.get_task_case_dicts(task_id, [_CASE_ID2])[0]['case_snapshot']
        assert frozen['name'] == '锁定用例'
    finally:
        from task_service.infrastructure.persistence.models import Task, TaskCase
        session = get_db_session()
        session.query(TaskCase).filter(TaskCase.test_case_id == _CASE_ID2).delete(synchronize_session=False)
        session.query(Task).filter(Task.name == '版本锁定任务').delete(synchronize_session=False)
        session.commit()
        remove_db_session()
        _cleanup(_CASE_ID2)


def test_execution_loads_locked_snapshot_without_live_lookup(db):
    """执行器优先读任务锁定快照，不再查询实时用例详情。"""
    from api_test_service.core import api_executor as mod
    from api_test_service.core.api_executor import APIExecutor

    snapshot = {
        'id': _CASE_ID,
        'name': '锁定快照用例',
        'config': {'rounds': [{'round_number': 1, 'audios': []}]},
        'algorithm_params': [],
        'reference_params': [],
        'algorithm_type': 'asr',
    }

    def _boom(*args, **kwargs):
        raise AssertionError('锁定快照存在时不应查询实时用例详情')

    original = mod._testcase_acl.get_test_case_detail
    mod._testcase_acl.get_test_case_detail = _boom
    try:
        executor = object.__new__(APIExecutor)
        loaded = executor._load_case_config(_CASE_ID, snapshot)
        assert loaded['rounds'][0]['round_number'] == 1
    finally:
        mod._testcase_acl.get_test_case_detail = original


def test_crud_create_and_update_hooks(db, monkeypatch):
    """真实 CRUD 服务：创建即 r1+初始版本；保存写隐性修订；勾选才生成显式版本。"""
    import importlib
    crud_mod = importlib.import_module('task_service.application.testcase.testcase_crud_service')
    from task_service.application.testcase.testcase_version_service import (
        testcase_version_service as svc,
    )
    from task_service.infrastructure.persistence.models import TestCaseGroup

    monkeypatch.setattr(crud_mod, '_apply_reference_params_to_config', lambda tc: None)
    svc_crud = crud_mod.TestCaseCrudService()

    # 清理同名分组，避免唯一约束
    session = get_db_session()
    session.query(TestCaseGroup).filter(TestCaseGroup.name == '版本化测试分组').delete(synchronize_session=False)
    session.commit()

    created = svc_crud.create({
        'name': 'CRUD版本化用例',
        'group': '版本化测试分组',
        'config': {'rounds': [{'round_number': 1, 'audios': []}]},
        'algorithm_type': 'asr',
    })
    assert created['success'] is True, created
    case_id = created['data']['id']
    try:
        assert re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}', created['data']['version_name'])
        assert svc.list_versions(case_id)['data']['total'] == 1
        assert svc.list_revisions(case_id)['data']['total'] == 1

        # 普通保存（不勾选生成版本）：仅追加审计修订
        updated = svc_crud.update(case_id, {
            'name': 'CRUD版本化用例-修改',
            'change_note': '小修小改',
        })
        assert updated['success'] is True, updated
        assert updated['data']['version'] is None
        assert svc.list_revisions(case_id)['data']['total'] == 2
        assert svc.list_versions(case_id)['data']['total'] == 1
        rev_no = updated['data']['revision_no']
        assert rev_no == 2

        # 乐观锁：旧修订号保存返回 409
        conflict = svc_crud.update(case_id, {
            'name': '并发修改',
            'base_revision_no': 1,
        })
        assert conflict['success'] is False and conflict['code'] == 409

        # 勾选生成新版本：同时追加修订并生成显式版本
        updated2 = svc_crud.update(case_id, {
            'name': 'CRUD版本化用例-正式版',
            'base_revision_no': 2,
            'change_note': '正式修改',
            'create_version': True,
            'version_note': '正式版本说明',
        })
        assert updated2['success'] is True, updated2
        assert updated2['data']['version'] is not None
        versions = svc.list_versions(case_id)['data']
        assert versions['total'] == 2
        assert versions['has_unversioned_changes'] is False
        assert versions['items'][0]['note'] == '正式版本说明'
        assert re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}', versions['current_version_name'])
    finally:
        _cleanup(case_id)
        session = get_db_session()
        session.query(TestCaseGroup).filter(TestCaseGroup.name == '版本化测试分组').delete(synchronize_session=False)
        session.commit()
        remove_db_session()
