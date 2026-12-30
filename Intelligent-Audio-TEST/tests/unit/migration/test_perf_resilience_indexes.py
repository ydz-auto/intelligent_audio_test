# -*- coding: utf-8 -*-
"""Perf P3 迁移脚本静态守卫：索引清单、幂等/并发语义与引导链接线。"""
import importlib.util
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ.setdefault('DATABASE_URL', 'postgresql://u:p@localhost:1/unused')


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_SCRIPT_REL = 'scripts/migrations/202612/add_perf_resilience_indexes.py'


def test_indexes_are_concurrent_idempotent():
    mod = _load(os.path.join(PROJECT_ROOT, _SCRIPT_REL), 'perf_resilience_idx')
    names = {name for name, *_ in mod.INDEXES}
    assert {
        'idx_test_tasks_deleted_created_id',
        'idx_test_cases_deleted_created_id',
        'idx_test_reports_deleted_created_id',
        'idx_favorites_type_entity',
        'idx_test_tasks_name_trgm',
        'idx_test_cases_name_trgm',
        'idx_test_cases_id_trgm',
    } <= names
    for name, table, ddl, rollback, is_trgm in mod.INDEXES:
        assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in ddl, name
        assert 'DROP INDEX CONCURRENTLY IF EXISTS' in rollback, name
        assert name in ddl and table in ddl
        assert mod.EXTENSION == 'pg_trgm'
        if is_trgm:
            assert 'gin_trgm_ops' in ddl and 'deleted = false' in ddl


def test_bootstrap_chain_wiring():
    bootstrap = _load(
        os.path.join(PROJECT_ROOT, 'docker', 'db_bootstrap_entrypoint.py'),
        'perf_resilience_bootstrap')
    scripts = [step[1] for step in bootstrap.BOOTSTRAP_STEPS]
    assert _SCRIPT_REL in scripts
    assert _SCRIPT_REL in bootstrap.PROD_DDL_SCRIPTS
    assert scripts.index(_SCRIPT_REL) < scripts.index(
        'scripts/migrations/202610/analyze_stale_statistics_int1741.py')
    step = next(s for s in bootstrap.BOOTSTRAP_STEPS if s[1] == _SCRIPT_REL)
    assert step[2:] == ('--apply',)
