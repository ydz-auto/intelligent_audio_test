# -*- coding: utf-8 -*-
"""INT-211 回归：副本参数行在各表内拥有独立 id，不改写源算法行（真实 SQLite 持久化链路）。

背景：tests/api/test_int211_clone_row_isolation_live.py 在隔离栈首跑失败，报
「副本参数行复用了源算法行 id」。排查确认后端写入链路正常，失败来自用例断言：
该用例把 device / api / case 三张参数表的 id 合并成一个集合比较，而三表各自独立
自增（隔离库 seed 后 device 12 行、api 25 行、case 12 行）：
- 源算法：device id=13,14；api id=26；case id=13
- 副本：  device id=15,16；api id=27；case id=14
副本 case 行 id=14 与源 device 行 id=14 数值相同，但不是同一行。正确的行隔离口径
是「同表内副本 id 与源 id 无交集 + 副本行归属副本 algorithm_type + 源行零改写」。

本文件用文件型 SQLite + algorithm_service 真实 servicer/handler/仓储按
AlgorithmCrudService 的调用序列创建源与副本（含 seed 行占位 12/25/12），锁定
后端行为并防止跨表 id 误判回归。
"""
import json
import os
import sys

import pytest
from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')


@compiles(BigInteger, 'sqlite')
def _render_bigint_as_integer_sqlite(type_, compiler, **kw):
    return 'INTEGER'


_SOURCE = 'int211_unit_src'
_CLONE = 'int211_unit_copy'
_SEED = 'int211_unit_seed'

_ALL_TABLES = (
    'AlgorithmGroup', 'AlgorithmDefinition', 'AlgorithmDeviceParam',
    'AlgorithmApiParam', 'CaseAlgorithmParam', 'AlgorithmReferenceParam',
    'ParamMapping', 'AlgorithmDimensionRelation',
)


@pytest.fixture(scope='module')
def db():
    from shared.models.database import init_db, get_engine, remove_db_session, Base

    init_db(pool_size=3)
    engine = get_engine()
    assert ':memory:' not in str(engine.url), (
        f'INT-211 持久化回归需要文件型 sqlite，实际绑定 {engine.url}'
    )
    remove_db_session()
    from algorithm_service.infrastructure.persistence import models as _models
    tables = [getattr(_models, name).__table__ for name in _ALL_TABLES]
    Base.metadata.create_all(bind=engine, tables=tables)
    yield
    remove_db_session()


def _clear_all():
    from shared.models.database import get_db_session
    from algorithm_service.infrastructure.persistence import models as _models
    session = get_db_session()
    for name in _ALL_TABLES:
        session.query(getattr(_models, name)).delete()
    session.commit()
    session.expunge_all()


@pytest.fixture()
def clean_tables(db):
    _clear_all()
    yield
    _clear_all()


@pytest.fixture(autouse=True)
def _no_cache_refresh(monkeypatch):
    """算法配置缓存刷新依赖其它表/Redis，本测试只验证持久化行 id。"""
    from algorithm_service.interfaces.grpc.mixins.param_helpers import _ParamBaseMixin
    monkeypatch.setattr(
        _ParamBaseMixin, '_invalidate_cache',
        staticmethod(lambda *args, **kwargs: None),
    )


def _servicer():
    from algorithm_service.interfaces.grpc.servicers import AlgorithmDefinitionServicer
    return AlgorithmDefinitionServicer()


def _create_definition(servicer, algo_type, name):
    from shared.proto import algorithm_service_pb2 as pb
    resp = servicer.CreateAlgorithmDefinition(
        pb.CreateAlgorithmDefinitionRequest(data=json.dumps({
            'type': algo_type, 'name': name, 'status': 'online',
        }))
    )
    assert resp.success, resp.message


def _create_param(servicer, algo_type, kind, item):
    from shared.proto import algorithm_service_pb2 as pb
    payload = dict(item)
    payload['algorithm_type'] = algo_type
    payload['param_type_source'] = kind
    resp = servicer.CreateParam(
        pb.CreateParamRequest(data=json.dumps(payload, ensure_ascii=False))
    )
    assert resp.success, resp.message
    return json.loads(resp.data)


def _create_case_param(servicer, algo_type, item):
    from shared.proto import algorithm_service_pb2 as pb
    payload = dict(item)
    payload['algorithm_type'] = algo_type
    resp = servicer.CreateCaseParam(
        pb.CreateCaseParamRequest(data=json.dumps(payload, ensure_ascii=False))
    )
    assert resp.success, resp.message
    return json.loads(resp.data)


def _create_mapping(servicer, algo_type, item):
    from shared.proto import algorithm_service_pb2 as pb
    payload = dict(item)
    payload['algorithm_type'] = algo_type
    resp = servicer.CreateMapping(
        pb.CreateMappingRequest(data=json.dumps(payload, ensure_ascii=False))
    )
    assert resp.success, resp.message
    return json.loads(resp.data)


def _seed_rows(servicer):
    """按 db_bootstrap seed 口径占位：device 12 / api 25 / case 12。"""
    from algorithm_service.infrastructure.persistence import models as _models
    from shared.models.database import get_db_session
    session = get_db_session()
    session.add(_models.AlgorithmDefinition(
        type=_SEED, name='seed', status='online', deleted=False))
    session.flush()
    for i in range(12):
        session.add(_models.AlgorithmDeviceParam(
            algorithm_type=_SEED, param_code=f'seed_dev_{i}', param_name=f'dev{i}',
            param_type='text', direction='output', ui_order=i, deleted=False))
    for i in range(25):
        session.add(_models.AlgorithmApiParam(
            algorithm_type=_SEED, param_code=f'seed_api_{i}', param_name=f'api{i}',
            param_type='text', direction='input', ui_order=i, deleted=False))
    for i in range(12):
        session.add(_models.CaseAlgorithmParam(
            algorithm_type=_SEED, param_code=f'seed_case_{i}', param_name=f'case{i}',
            param_type='text', ui_order=i, scope='common', deleted=False))
    session.commit()
    session.expunge_all()


_DEVICE_PARAMS = [
    {'param_code': 'audio_channel', 'param_name': '声道', 'param_type': 'number',
     'direction': 'output', 'required': True, 'ui_order': 3, 'hidden': False},
    {'param_code': 'sample_rate', 'param_name': '采样率', 'param_type': 'text',
     'direction': 'input', 'required': False, 'ui_order': 1, 'hidden': False},
]
_API_PARAMS = [
    {'param_code': 'api_lang', 'param_name': '语言', 'param_type': 'text',
     'direction': 'input', 'required': False, 'ui_order': 0, 'hidden': False},
]
_CASE_PARAMS = [
    {'param_code': 'lang', 'param_name': '语言', 'param_type': 'text',
     'required': True, 'ui_order': 0, 'hidden': False, 'scope': 'common'},
]
_MAPPINGS = [
    {'source': 'device', 'source_param': 'asr_text', 'source_direction': 'output',
     'target_param': 'text', 'transform_type': 'none'},
]


def _create_algorithm(servicer, algo_type, name):
    _create_definition(servicer, algo_type, name)
    for item in _DEVICE_PARAMS:
        _create_param(servicer, algo_type, 'device', item)
    for item in _API_PARAMS:
        _create_param(servicer, algo_type, 'api', item)
    for item in _CASE_PARAMS:
        _create_case_param(servicer, algo_type, item)
    for item in _MAPPINGS:
        _create_mapping(servicer, algo_type, item)


def _snapshot(servicer, algo_type):
    """源/副本行快照：按表收集 (id, algorithm_type, code, 关键字段)。"""
    from algorithm_service.infrastructure.persistence import models as _models
    from shared.models.database import get_db_session
    session = get_db_session()
    rows = {
        'device': session.query(_models.AlgorithmDeviceParam).filter_by(
            algorithm_type=algo_type, deleted=False).order_by(
            _models.AlgorithmDeviceParam.id).all(),
        'api': session.query(_models.AlgorithmApiParam).filter_by(
            algorithm_type=algo_type, deleted=False).order_by(
            _models.AlgorithmApiParam.id).all(),
        'case': session.query(_models.CaseAlgorithmParam).filter_by(
            algorithm_type=algo_type, deleted=False).order_by(
            _models.CaseAlgorithmParam.id).all(),
        'mapping': session.query(_models.ParamMapping).filter_by(
            algorithm_type=algo_type, deleted=False).order_by(
            _models.ParamMapping.id).all(),
    }
    return {
        'device': [(r.id, r.algorithm_type, r.param_code, r.param_name,
                    r.direction, r.ui_order) for r in rows['device']],
        'api': [(r.id, r.algorithm_type, r.param_code, r.param_name)
                for r in rows['api']],
        'case': [(r.id, r.algorithm_type, r.param_code, r.scope)
                 for r in rows['case']],
        'mapping': [(r.id, r.algorithm_type, r.source_param, r.target_param)
                    for r in rows['mapping']],
    }


def test_clone_rows_get_independent_per_table_ids_and_do_not_touch_source(clean_tables):
    """与 int211 实机场景一致：seed 12/25/12 后复制，副本行同表独立、源行零改写。"""
    servicer = _servicer()
    _seed_rows(servicer)
    _create_algorithm(servicer, _SOURCE, 'INT211源算法')
    source_snapshot = _snapshot(servicer, _SOURCE)

    _create_algorithm(servicer, _CLONE, 'INT211源算法 (副本)')
    clone_snapshot = _snapshot(servicer, _CLONE)

    # 与隔离库一致的定位：源 device=13,14 / api=26 / case=13；副本 device=15,16 /
    # api=27 / case=14。副本 case id=14 与源 device id=14 跨表数值撞号。
    assert [r[0] for r in source_snapshot['device']] == [13, 14]
    assert [r[0] for r in source_snapshot['api']] == [26]
    assert [r[0] for r in source_snapshot['case']] == [13]
    assert [r[0] for r in clone_snapshot['device']] == [15, 16]
    assert [r[0] for r in clone_snapshot['api']] == [27]
    assert [r[0] for r in clone_snapshot['case']] == [14]
    assert clone_snapshot['case'][0][0] in {r[0] for r in source_snapshot['device']}

    # 正确口径：三张参数表逐表校验 id 不重叠、归属副本；映射行同样独立。
    for table in ('device', 'api', 'case', 'mapping'):
        src_ids = {r[0] for r in source_snapshot[table]}
        clone_ids = {r[0] for r in clone_snapshot[table]}
        assert clone_ids and clone_ids.isdisjoint(src_ids), (
            f'{table} 副本行 id 与源行重叠: {clone_ids & src_ids}')
        assert all(r[1] == _CLONE for r in clone_snapshot[table]), (
            f'{table} 副本行未归属副本算法')
        assert len(clone_snapshot[table]) == len(source_snapshot[table])

    # 字段值逐项保留（按 param_code 对照）。
    src_dev = {r[2]: r for r in source_snapshot['device']}
    clone_dev = {r[2]: r for r in clone_snapshot['device']}
    assert clone_dev['audio_channel'][3:] == src_dev['audio_channel'][3:]
    assert clone_dev['sample_rate'][3:] == src_dev['sample_rate'][3:]

    # 副本创建后源算法行零改写。
    assert _snapshot(servicer, _SOURCE) == source_snapshot


def test_combined_cross_table_id_check_would_false_positive_but_per_table_passes(clean_tables):
    """锁定误判根因：跨表 id 合并比较会误报「复用」，逐表比较通过。"""
    servicer = _servicer()
    _seed_rows(servicer)
    _create_algorithm(servicer, _SOURCE, 'INT211源算法')
    source_snapshot = _snapshot(servicer, _SOURCE)
    _create_algorithm(servicer, _CLONE, 'INT211源算法 (副本)')
    clone_snapshot = _snapshot(servicer, _CLONE)

    # 旧 live 用例的合并集合比较（错误口径）：命中数值撞号 14。
    legacy_src_ids = (
        {r[0] for r in source_snapshot['device']}
        | {r[0] for r in source_snapshot['api']}
        | {r[0] for r in source_snapshot['case']}
    )
    legacy_clone_ids = (
        {r[0] for r in clone_snapshot['device']}
        | {r[0] for r in clone_snapshot['api']}
        | {r[0] for r in clone_snapshot['case']}
    )
    assert legacy_clone_ids & legacy_src_ids == {14}

    # 正确口径：同表内无交集。
    for table in ('device', 'api', 'case'):
        src_ids = {r[0] for r in source_snapshot[table]}
        clone_ids = {r[0] for r in clone_snapshot[table]}
        assert clone_ids.isdisjoint(src_ids)
