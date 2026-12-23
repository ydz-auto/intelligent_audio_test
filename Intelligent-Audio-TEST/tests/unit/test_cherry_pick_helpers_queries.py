# -*- coding: utf-8 -*-
"""cherry_pick_helpers 只读查询函数单测（monkeypatch get_db_session，不触达真实库）。"""
import os
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from task_service.application.task.cherry_pick_service import helpers as cph
from shared.utils.status_constants import RESULT_TYPE_PENDING


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *args, **kwargs):
        return self

    def options(self, *args, **kwargs):
        return self

    def all(self):
        return self.rows


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.closed = False

    def query(self, *args, **kwargs):
        return _Query(self.rows)

    def close(self):
        self.closed = True


def _patch_session(monkeypatch, rows):
    sessions = []

    def fake_get_db_session():
        s = _Session(rows)
        sessions.append(s)
        return s

    import shared.models.database as db
    monkeypatch.setattr(db, 'get_db_session', fake_get_db_session)
    return sessions


def test_case_name_map(monkeypatch):
    _patch_session(monkeypatch, [('c1', '用例一'), ('c2', None)])
    assert cph.case_name_map(['c1', 'c2', '']) == {'c1': '用例一', 'c2': None}
    assert cph.case_name_map([]) == {}


def test_case_meta_map_without_duration(monkeypatch):
    import sqlalchemy.orm
    import task_service.infrastructure.persistence.models as models_mod

    class _Col:
        def in_(self, ids):
            return self

        def __eq__(self, other):
            return self

    class _FakeTestCase:
        id = _Col()
        name = _Col()
        deleted = _Col()
        tags = _Col()
        group = _Col()

    monkeypatch.setattr(models_mod, 'TestCase', _FakeTestCase)
    monkeypatch.setattr(sqlalchemy.orm, 'joinedload', lambda attr: attr)

    tc = SimpleNamespace(
        id='c1', name='用例一', algorithm_type='voice_llm',
        tags=[SimpleNamespace(name='t1'), SimpleNamespace(name='t1'), SimpleNamespace(name='t2')],
        group_id=5, group=SimpleNamespace(name='分组一'),
        config={'rounds': [{'r': 1}, {'r': 2}]},
    )
    _patch_session(monkeypatch, [tc])
    out = cph.case_meta_map(['c1'], with_duration=False)
    assert out['c1'] == {
        'case_name': '用例一',
        'algorithm_type': 'voice_llm',
        'tags': ['t1', 't2'],
        'group_id': 5,
        'group_name': '分组一',
        'duration': None,
        'rounds': 2,
    }
    assert cph.case_meta_map([]) == {}


def test_source_result_snapshots_maps_rows_and_default_type(monkeypatch):
    created = datetime(2026, 1, 2, 3, 4, 5)
    _patch_session(monkeypatch, [
        (11, None, 'completed', created, 'c1', 3, None),
        (12, 'voice_llm', 'failed', None, 'c2', None, 7),
    ])
    out = cph.source_result_snapshots([12, 11, 11])
    assert out[11] == {
        'result_type': RESULT_TYPE_PENDING,
        'execution_status': 'completed',
        'result_created_at': created.isoformat(),
        'test_case_id': 'c1',
        'device_id': 3,
        'api_id': None,
    }
    assert out[12]['result_type'] == 'voice_llm'
    assert out[12]['result_created_at'] is None
    assert cph.source_result_snapshots([]) == {}


def test_inherit_case_devices_dedupes_and_skips_blank_route(monkeypatch):
    rows = [
        SimpleNamespace(test_case_id='c1', device_type='physical', device_id=3, lab_id=1),
        SimpleNamespace(test_case_id='c1', device_type='http_api', device_id=4, lab_id=2),
        SimpleNamespace(test_case_id='c2', device_type=None, device_id=5, lab_id=None),
        SimpleNamespace(test_case_id='c3', device_type='websocket_api', device_id=None, lab_id=None),
    ]
    _patch_session(monkeypatch, rows)
    results = {1: (SimpleNamespace(test_case_id='c1', device_id=3), SimpleNamespace(id=10)),
               2: (SimpleNamespace(test_case_id='c3', device_id=None), SimpleNamespace(id=10))}
    out = cph.inherit_case_devices(results)
    assert out == [
        {'case_id': 'c1', 'device_type': 'physical', 'device_id': 3, 'lab_id': 1},
        {'case_id': 'c3', 'device_type': 'websocket_api', 'device_id': None, 'lab_id': None},
    ]
    assert cph.inherit_case_devices({}) == []
