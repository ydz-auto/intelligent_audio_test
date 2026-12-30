# -*- coding: utf-8 -*-
"""agent_run.provider_id 漏迁移 / 漏引导链修复守卫。

原缺陷（quarantine.md 2026-12-30 第 1 条）：
- ``agent_models.AgentRun.provider_id`` 已写入 ORM，但建表迁移
  ``add_agent_runtime_tables.py`` 的 ``agent_run`` DDL 缺列；
- 独立补列迁移 ``add_agent_run_provider_id.py`` 未接入
  ``docker/db_bootstrap_entrypoint.py`` 的 ``BOOTSTRAP_STEPS`` /
  ``PROD_DDL_SCRIPTS``，存量库经引导链不会补列，新代码读取即 UndefinedColumn。

本文件钉死：ORM 与两处 DDL 口径一致、引导链位置（建表之后、ANALYZE 之前）与
prod 白名单、迁移脚本幂等（表缺失 / 列已存在 SKIP，干跑不执行，重复执行只加
一次列）。
"""
import importlib.util
import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

pytest.importorskip('psycopg2')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
_MIGRATION_REL = 'scripts/migrations/202611/add_agent_run_provider_id.py'
_RUNTIME_REL = 'scripts/migrations/202611/add_agent_runtime_tables.py'
_ANALYZE_REL = 'scripts/migrations/202610/analyze_stale_statistics_int1741.py'
_MIGRATION = os.path.join(PROJECT_ROOT, *_MIGRATION_REL.split('/'))
_RUNTIME = os.path.join(PROJECT_ROOT, *_RUNTIME_REL.split('/'))
_BOOTSTRAP = os.path.join(PROJECT_ROOT, 'docker', 'db_bootstrap_entrypoint.py')


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope='module')
def migration():
    return _load(_MIGRATION, 'agent_run_provider_id_migration')


@pytest.fixture(scope='module')
def runtime_migration():
    return _load(_RUNTIME, 'agent_runtime_tables_migration_for_provider')


class _StateDb:
    """跨多次 connect 共享的最小 schema 状态（表 / 列集合）。"""

    def __init__(self, table_exists=True, column_exists=False):
        self.tables = {'agent_run'} if table_exists else set()
        self.columns = {('agent_run', 'provider_id')} if column_exists else set()
        self.ddl = []


class _FakeCursor:
    def __init__(self, db):
        self.db = db
        self.executed = []
        self._last = None
        self.closed = False

    def execute(self, sql, params=None):
        text = ' '.join(sql.split())
        self.executed.append((text, params))
        if text.startswith('SELECT 1 FROM information_schema.tables'):
            table = params[0] if params else None
            self._last = (1,) if table in self.db.tables else None
        elif text.startswith('SELECT column_name FROM information_schema.columns'):
            table, column = params
            self._last = (column,) if (table, column) in self.db.columns else None
        elif text.startswith('ALTER TABLE'):
            self.db.ddl.append(text)
            self.db.columns.add(('agent_run', 'provider_id'))
            self._last = None
        else:
            self._last = None

    def fetchone(self):
        return self._last

    def close(self):
        self.closed = True


class _FakeConn:
    def __init__(self, db):
        self.db = db
        self._cursor = _FakeCursor(db)
        self.autocommit = False
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _patch_connect(monkeypatch, migration, db):
    def _connect(**kwargs):
        return _FakeConn(db)
    monkeypatch.setattr(migration, 'psycopg2',
                        SimpleNamespace(connect=_connect))


# ---------------------------------------------------------------- 口径一致性

def test_orm_and_both_ddls_declare_same_provider_id_column(migration, runtime_migration):
    from sqlalchemy import String
    from agent_service.infrastructure.persistence import models  # noqa: F401
    from shared.models.database import Base

    column = Base.metadata.tables['agent_run'].columns['provider_id']
    assert isinstance(column.type, String)
    assert column.type.length == 64
    assert column.nullable is True

    assert (migration.TABLE, migration.COLUMN, migration.COLUMN_TYPE) == (
        'agent_run', 'provider_id', 'VARCHAR(64)')
    runtime_ddl = dict(runtime_migration.CREATE_TABLES)['agent_run']
    assert 'provider_id VARCHAR(64) NULL' in runtime_ddl


# ---------------------------------------------------------------- 引导链 / prod 白名单

def test_bootstrap_wires_migration_after_runtime_tables_before_analyze():
    bootstrap = _load(_BOOTSTRAP, 'provider_id_bootstrap')
    steps = [list(step) for step in bootstrap.BOOTSTRAP_STEPS]
    scripts = [step[1] for step in steps]
    assert _MIGRATION_REL in scripts
    idx = scripts.index(_MIGRATION_REL)
    assert idx > scripts.index(_RUNTIME_REL)
    assert idx < scripts.index(_ANALYZE_REL)
    assert steps[idx][0] == 'python'
    assert steps[idx][2:] == ['--apply']
    assert _MIGRATION_REL in bootstrap.PROD_DDL_SCRIPTS


def test_prod_profile_runs_migration_and_keeps_analyze_last(monkeypatch):
    monkeypatch.setenv('DB_BOOTSTRAP_PROFILE', 'prod')
    bootstrap = _load(_BOOTSTRAP, 'provider_id_bootstrap_prod')
    scripts = [step[1] for step in bootstrap.select_steps()]
    assert _MIGRATION_REL in scripts
    assert scripts[-1] == _ANALYZE_REL


# ---------------------------------------------------------------- 幂等与干跑

def test_skip_when_agent_run_table_missing(monkeypatch, migration, capsys):
    db = _StateDb(table_exists=False)
    _patch_connect(monkeypatch, migration, db)
    migration.migrate()
    assert db.ddl == []
    assert '不存在' in capsys.readouterr().out


def test_skip_when_column_already_exists(monkeypatch, migration, capsys):
    db = _StateDb(table_exists=True, column_exists=True)
    _patch_connect(monkeypatch, migration, db)
    migration.migrate()
    assert db.ddl == []
    assert '已存在' in capsys.readouterr().out


def test_dry_run_does_not_execute_alter(monkeypatch, migration, capsys):
    db = _StateDb(table_exists=True, column_exists=False)
    _patch_connect(monkeypatch, migration, db)
    migration.migrate(dry_run=True)
    assert db.ddl == []
    out = capsys.readouterr().out
    assert '[DRY-RUN]' in out
    assert 'ALTER TABLE agent_run ADD COLUMN provider_id VARCHAR(64)' in out


def test_apply_then_second_run_is_idempotent(monkeypatch, migration, capsys):
    db = _StateDb(table_exists=True, column_exists=False)
    _patch_connect(monkeypatch, migration, db)

    migration.migrate()
    assert db.ddl == ['ALTER TABLE agent_run ADD COLUMN provider_id VARCHAR(64)']
    first_out = capsys.readouterr().out
    assert '[EXEC]' in first_out and '[DONE]' in first_out

    migration.migrate()
    assert db.ddl == ['ALTER TABLE agent_run ADD COLUMN provider_id VARCHAR(64)']
    assert '已存在' in capsys.readouterr().out
