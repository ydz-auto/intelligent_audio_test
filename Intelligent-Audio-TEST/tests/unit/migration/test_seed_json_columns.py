# -*- coding: utf-8 -*-
"""scripts/seed.py JSON/JSONB 列序列化回归（全新库 seed DatatypeMismatch 修复）。

背景：全新库执行 ``scripts/seed.py --apply`` 时 system_options.value 为 JSONB，
dimensions / devices / spl_mappings / apis / benchmark_metric_mappings 等表
含 JSON 列；psycopg2 无法适配 dict/list，bool/int 直传 JSON 列则报
DatatypeMismatch（column is of type jsonb but expression is of type boolean）。

本文件不连数据库，用伪游标验证：
1. encode_value 对 JSON 列正确 json.dumps（bool/int/str/dict/list），None 保持 NULL；
2. run() 按 information_schema 发现的 JSON/JSONB 列名自动序列化，普通 bool 列原样；
3. INSERT 与 UPDATE 路径都拿到序列化后的值。
"""
import importlib.util
import json
import os
import re

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
_SEED_SCRIPT = os.path.join(PROJECT_ROOT, 'scripts', 'seed.py')


def _load_seed_module():
    spec = importlib.util.spec_from_file_location('unit_seed_json_columns', _SEED_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seed = _load_seed_module()


class _FakeCursor:
    """最小伪游标：模拟 information_schema 查询、查找/插入/更新捕获。"""

    def __init__(self, metadata, existing=None):
        self.metadata = metadata  # table -> {'cols': {col: nullable}, 'json': set()}
        self.existing = existing or {}  # table -> existing id（默认无行）
        self.executions = []
        self._last = []
        self._next_id = 100

    def execute(self, sql, params=None):
        self.executions.append((sql, params))
        if 'FROM information_schema.columns' in sql:
            table = params[1]
            meta = self.metadata.get(table)
            if not meta:
                self._last = []
            elif "data_type IN ('json', 'jsonb')" in sql:
                self._last = [(col,) for col in sorted(meta['json'])]
            else:
                self._last = [
                    (col, 'YES' if nullable else 'NO')
                    for col, nullable in meta['cols'].items()
                ]
            return
        if sql.startswith('SELECT') and 'LIMIT 1' in sql:
            if '"system_options"' in sql:
                table = 'system_options'
            else:
                table = re.search(r'public\."([^"]+)"', sql).group(1)
            if table in self.existing:
                self._last = [(self.existing[table],)]
            else:
                self._last = []
            return
        if sql.startswith('INSERT') and sql.endswith('RETURNING id'):
            self._last = [(self._next_id,)]
            self._next_id += 1
            return
        self._last = []

    def fetchall(self):
        return list(self._last)

    def fetchone(self):
        return self._last[0] if self._last else None


def _insert_rows(cur, table):
    rows = []
    for sql, params in cur.executions:
        if not sql.startswith(f'INSERT INTO {seed.SCHEMA}."{table}"'):
            continue
        cols_text = re.search(r'\((.*?)\)\s+VALUES', sql).group(1)
        cols = [part.strip().strip('"') for part in cols_text.split(',')]
        rows.append(dict(zip(cols, params)))
    return rows


def _update_rows(cur, table):
    rows = []
    for sql, params in cur.executions:
        if not sql.startswith(f'UPDATE {seed.SCHEMA}."{table}" SET'):
            continue
        sets_text = re.search(r'SET (.*?) WHERE', sql).group(1)
        cols = [part.split('=')[0].strip().strip('"') for part in sets_text.split(',')]
        rows.append(dict(zip(cols, params)))
    return rows


_METADATA = {
    'system_options': {
        'cols': {'key': False, 'value': False, 'updated_at': False},
        'json': {'value'},
    },
    'roles': {
        'cols': {'id': False, 'name': False, 'description': True, 'is_system': False},
        'json': set(),
    },
    'dimensions': {
        'cols': {
            'id': False, 'name': False, 'task_type_code': False,
            'parent_dimension_id': True, 'rule': True, 'api_endpoints': True,
            'exclude_rounds': True, 'status': False,
        },
        'json': {'rule', 'api_endpoints', 'exclude_rounds'},
    },
}


def _sample_data():
    return {'tables': {
        'system_options': [
            {'key': 'flag', 'value': False},
            {'key': 'count', 'value': 30},
            {'key': 'text', 'value': 'CHANGE_ME'},
        ],
        'roles': [
            {'id': 1, 'name': 'admin', 'description': None, 'is_system': True},
        ],
        'dimensions': [
            {
                'id': 7, 'name': 'dim', 'task_type_code': 'wer',
                'parent_dimension_id': None,
                'rule': {'rules': [], 'defaultScore': 0},
                'api_endpoints': [{'url': 'http://x', 'priority': 1}],
                'exclude_rounds': [],
                'status': True,
            },
        ],
    }}


class TestSeedJsonColumns:
    def test_encode_value_by_column_type(self):
        assert seed.encode_value(False, True) == 'false'
        assert seed.encode_value(30, True) == '30'
        assert seed.encode_value('CHANGE_ME', True) == '"CHANGE_ME"'
        assert json.loads(seed.encode_value({'a': [1, True]}, True)) == {'a': [1, True]}
        assert seed.encode_value(None, True) is None
        # 普通列原样（bool 仍走 Boolean 列适配）
        assert seed.encode_value(True, False) is True
        assert seed.encode_value(3, False) == 3

    def test_run_serializes_json_columns_on_insert(self):
        cur = _FakeCursor(_METADATA)
        stats, _, _ = seed.run(
            cur, _sample_data(), {'system', 'rbac', 'evaluation'}, apply=True)

        opts = _insert_rows(cur, 'system_options')
        assert [row['key'] for row in opts] == ['flag', 'count', 'text']
        assert [row['value'] for row in opts] == ['false', '30', '"CHANGE_ME"']

        roles = _insert_rows(cur, 'roles')
        assert len(roles) == 1
        assert roles[0]['is_system'] is True
        assert roles[0]['description'] is None

        dims = _insert_rows(cur, 'dimensions')
        assert len(dims) == 1
        dim = dims[0]
        assert json.loads(dim['rule']) == {'rules': [], 'defaultScore': 0}
        assert json.loads(dim['api_endpoints']) == [{'url': 'http://x', 'priority': 1}]
        assert json.loads(dim['exclude_rounds']) == []
        assert dim['status'] is True  # 非 JSON 布尔列保持 Python bool
        assert stats['system_options']['insert'] == 3

    def test_run_serializes_json_columns_on_update(self):
        cur = _FakeCursor(_METADATA, existing={'system_options': 1})
        seed.run(
            cur, _sample_data(), {'system', 'rbac', 'evaluation'}, apply=True)

        updates = _update_rows(cur, 'system_options')
        assert [row['value'] for row in updates] == ['false', '30', '"CHANGE_ME"']
        # key 自然键条件参数在 UPDATE WHERE 中，确认未把原始 bool 传入
        for sql, params in cur.executions:
            if sql.startswith('UPDATE public."system_options" SET'):
                assert not any(isinstance(p, bool) for p in params)
