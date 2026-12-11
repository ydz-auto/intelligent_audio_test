# -*- coding: utf-8 -*-
"""执行前修改逐目标执行方式（Task.config.target_modes）。

覆盖：
- 纯校验：归一化（枚举/类型）、恰好覆盖任务全部执行目标一次；
- 服务链路：非运行态可改并落库、清空=全并行、运行态禁改、覆盖不完整 400。
"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest

from shared.models.database import (
    Base, get_db_session, get_engine, init_db, remove_db_session,
)
from shared.utils.status_constants import TaskStatus

_CASE_ID = 'target-modes-case'
_DEVICE_A = '13'
_DEVICE_B = '9'


@pytest.fixture(scope='module')
def db():
    from task_service.infrastructure.persistence.models import (
        Task, TaskAPI, TaskCase, TaskDevice, TestCase,
    )
    init_db(pool_size=2)
    Base.metadata.create_all(
        bind=get_engine(),
        tables=[Task.__table__, TaskCase.__table__, TestCase.__table__,
                TaskDevice.__table__, TaskAPI.__table__],
    )
    yield
    remove_db_session()


def _create_task():
    from task_service.infrastructure.persistence.models import TestCase
    from task_service.infrastructure.persistence.task_repository import task_repository

    session = get_db_session()
    try:
        if session.get(TestCase, _CASE_ID) is None:
            session.add(TestCase(id=_CASE_ID, name=_CASE_ID, config={}))
            session.commit()
    finally:
        session.close()

    return task_repository.create_task_with_relations(
        name='执行方式任务',
        description='',
        config={'concurrent_tasks': 4},
        algorithm_type=None,
        algorithm_params=None,
        case_ids=[_CASE_ID],
        device_ids=[],
        api_ids=[],
        created_by=None,
        case_devices=[
            {'case_id': _CASE_ID, 'device_type': 'physical', 'device_id': _DEVICE_A},
            {'case_id': _CASE_ID, 'device_type': 'physical', 'device_id': _DEVICE_B},
        ],
    )


def _read_config(task_id):
    from task_service.infrastructure.persistence.models import Task
    session = get_db_session()
    try:
        task = session.get(Task, task_id)
        return dict(task.config or {})
    finally:
        session.close()


def _set_status(task_id, status):
    from task_service.infrastructure.persistence.models import Task
    session = get_db_session()
    try:
        task = session.get(Task, task_id)
        task.status = status
        session.commit()
    finally:
        session.close()


def _modes(mode_a='serial', mode_b='parallel'):
    return [
        {'target_type': 'device', 'target_id': int(_DEVICE_A), 'mode': mode_a},
        {'target_type': 'device', 'target_id': int(_DEVICE_B), 'mode': mode_b},
    ]


def test_normalize_and_coverage_rules():
    from task_service.domain.services.target_modes import (
        TargetModesValidationError,
        normalize_target_modes,
        validate_target_modes_coverage,
    )

    assert normalize_target_modes(None) == []
    with pytest.raises(TargetModesValidationError):
        normalize_target_modes([{'target_type': 'robot', 'target_id': 1}])
    with pytest.raises(TargetModesValidationError):
        normalize_target_modes([{'target_type': 'device', 'target_id': 1, 'mode': 'fast'}])

    items = normalize_target_modes(
        [{'target_type': 'device', 'target_id': '13'}, {'target_type': 'device', 'target_id': 9}])
    assert items[0] == {'target_type': 'device', 'target_id': 13, 'mode': 'parallel'}

    keys = [('device', _DEVICE_A), ('device', _DEVICE_B)]
    validate_target_modes_coverage(items, keys)
    with pytest.raises(TargetModesValidationError, match='缺失'):
        validate_target_modes_coverage(items[:1], keys)
    with pytest.raises(TargetModesValidationError, match='多余'):
        validate_target_modes_coverage(
            items + [{'target_type': 'api', 'target_id': 99, 'mode': 'parallel'}], keys)
    with pytest.raises(TargetModesValidationError, match='重复'):
        validate_target_modes_coverage(
            items + [{'target_type': 'device', 'target_id': 13, 'mode': 'serial'}], keys)


def test_update_target_modes_persists_before_execution(db):
    from task_service.application.task.task_crud_service import task_crud_service

    task_id = _create_task()
    result = task_crud_service.update(task_id, {'target_modes': _modes()})

    assert result['success'] is True
    config = _read_config(task_id)
    assert config['target_modes'] == _modes()
    # 其它 config 键不受影响
    assert config['concurrent_tasks'] == 4


def test_update_target_modes_rejects_incomplete_coverage(db):
    from task_service.application.task.task_crud_service import task_crud_service

    task_id = _create_task()
    result = task_crud_service.update(task_id, {'target_modes': _modes()[:1]})

    assert result['success'] is False
    assert result['code'] == 400
    assert '缺失' in result['message']
    assert 'target_modes' not in _read_config(task_id)


def test_update_target_modes_rejects_running_task(db):
    from task_service.application.task.task_crud_service import task_crud_service

    task_id = _create_task()
    _set_status(task_id, TaskStatus.RUNNING)
    result = task_crud_service.update(task_id, {'target_modes': _modes()})

    assert result['success'] is False
    assert result['code'] == 400
    assert '不允许修改执行方式' in result['message']
    assert 'target_modes' not in _read_config(task_id)


def test_update_target_modes_none_clears_to_parallel(db):
    from task_service.application.task.task_crud_service import task_crud_service

    task_id = _create_task()
    assert task_crud_service.update(task_id, {'target_modes': _modes()})['success'] is True
    assert task_crud_service.update(task_id, {'target_modes': None})['success'] is True
    assert 'target_modes' not in _read_config(task_id)
