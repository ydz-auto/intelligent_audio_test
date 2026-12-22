# -*- coding: utf-8 -*-
"""迁移脚本：用例版本化（隐性审计修订 + 显式版本 + 任务锁定快照）。

背景：
- test_case_revisions：每次写入自动追加的隐性审计修订（完整快照，不可变）。
- test_case_versions：用户主动创建的显式版本，版本名按东八区日期时间精确到分钟。
- test_cases：新增 current_revision_no / current_version_id / current_version_name /
  current_version_revision_no。
- task_case_relations：新增 case_revision_no / case_version_id / case_version_name /
  case_snapshot，建任务时冻结用例快照，执行/重跑/重评估均读快照。

幂等性：
- 表/列存在即跳过；
- 存量用例仅在不存在任何修订时回填 r1 与初始版本（版本名取用例 created_at，
  精确到分钟），重复执行不重复插入。

用法:
    python scripts/migrations/202612/add_testcase_versioning.py [--dry-run]
"""
import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import psycopg2
from psycopg2.extras import RealDictCursor

from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_URI')
parsed = urlparse(DATABASE_URL) if DATABASE_URL else None

_CST = timezone(timedelta(hours=8))

CREATE_REVISIONS_SQL = '''
CREATE TABLE IF NOT EXISTS test_case_revisions (
    id BIGSERIAL PRIMARY KEY,
    test_case_id VARCHAR(50) NOT NULL,
    revision_no INTEGER NOT NULL,
    snapshot JSON NOT NULL,
    change_type VARCHAR(30) NOT NULL DEFAULT 'update',
    change_source VARCHAR(50),
    change_note TEXT,
    batch_id VARCHAR(50),
    created_by_user_id BIGINT,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_test_case_revision_no UNIQUE (test_case_id, revision_no)
)
'''
CREATE_REVISIONS_INDEX_SQL = '''
CREATE INDEX IF NOT EXISTS ix_test_case_revisions_test_case_id
    ON test_case_revisions (test_case_id)
'''

CREATE_VERSIONS_SQL = '''
CREATE TABLE IF NOT EXISTS test_case_versions (
    id VARCHAR(50) PRIMARY KEY,
    test_case_id VARCHAR(50) NOT NULL,
    version_name VARCHAR(64) NOT NULL,
    revision_no INTEGER NOT NULL,
    snapshot JSON NOT NULL,
    note TEXT,
    created_by_user_id BIGINT,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_test_case_version_name UNIQUE (test_case_id, version_name)
)
'''
CREATE_VERSIONS_INDEX_SQL = '''
CREATE INDEX IF NOT EXISTS ix_test_case_versions_test_case_id
    ON test_case_versions (test_case_id)
'''

TEST_CASE_COLUMNS = {
    'current_revision_no': "INTEGER DEFAULT 0",
    'current_version_id': "VARCHAR(50)",
    'current_version_name': "VARCHAR(64)",
    'current_version_revision_no': "INTEGER",
}

TASK_CASE_COLUMNS = {
    'case_revision_no': "INTEGER",
    'case_version_id': "VARCHAR(50)",
    'case_version_name': "VARCHAR(64)",
    'case_snapshot': "JSON",
}


def _table_exists(cur, table):
    cur.execute('SELECT to_regclass(%s) AS regclass', (table,))
    row = cur.fetchone()
    if row is None:
        return False
    if isinstance(row, dict):
        return row.get('regclass') is not None
    return row[0] is not None


def _column_exists(cur, table, column):
    cur.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name=%s AND column_name=%s",
        (table, column),
    )
    return cur.fetchone() is not None


def _fmt_version_name(value) -> str:
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is not None:
            dt = dt.astimezone(_CST)
        return dt.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, str) and value:
        try:
            return _fmt_version_name(datetime.fromisoformat(value.replace('Z', '+00:00')))
        except ValueError:
            pass
    return datetime.now(_CST).strftime('%Y-%m-%d %H:%M')


def _build_snapshot(case_row, tag_names):
    return {
        'id': case_row.get('id'),
        'name': case_row.get('name'),
        'description': case_row.get('description'),
        'group_id': case_row.get('group_id'),
        'config': case_row.get('config') or {},
        'algorithm_params': case_row.get('algorithm_params'),
        'reference_params': case_row.get('reference_params'),
        'algorithm_type': case_row.get('algorithm_type'),
        'strategy_id': case_row.get('strategy_id'),
        'strategy_overrides': case_row.get('strategy_overrides'),
        'tags': tag_names,
    }


def _backfill(cur, dry_run=False):
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'test_cases'"
    )
    available = {
        row['column_name'] if isinstance(row, dict) else row[0]
        for row in cur.fetchall()
    }
    select_cols = [c for c in (
        'id', 'name', 'description', 'group_id', 'config', 'algorithm_params',
        'reference_params', 'algorithm_type', 'strategy_id', 'strategy_overrides',
        'created_at', 'created_by_user_id', 'visibility', 'deleted',
    ) if c in available]
    if 'id' not in select_cols:
        print('[test_cases] 缺少 id 列，跳过回填')
        return
    cur.execute(f"SELECT {', '.join(select_cols)} FROM test_cases")
    cases = cur.fetchall()
    backfilled = 0
    for case in cases:
        case_id = case['id']
        cur.execute(
            'SELECT 1 FROM test_case_revisions WHERE test_case_id=%s LIMIT 1', (case_id,)
        )
        if cur.fetchone() is not None:
            continue
        cur.execute(
            'SELECT t.name FROM test_case_tags ct JOIN tags t ON t.id = ct.tag_id '
            'WHERE ct.test_case_id=%s',
            (case_id,),
        )
        tag_names = [r['name'] for r in cur.fetchall() if r.get('name')]
        snapshot = _build_snapshot(case, tag_names)
        created_at = case.get('created_at') or datetime.now(_CST)
        version_name = _fmt_version_name(created_at)
        # 同分钟重名兜底
        suffix = 2
        base_name = version_name
        while True:
            cur.execute(
                'SELECT 1 FROM test_case_versions WHERE test_case_id=%s AND version_name=%s',
                (case_id, version_name),
            )
            if cur.fetchone() is None:
                break
            version_name = f'{base_name} ({suffix})'
            suffix += 1
        if dry_run:
            backfilled += 1
            continue
        cur.execute(
            'INSERT INTO test_case_revisions '
            '(test_case_id, revision_no, snapshot, change_type, change_source, change_note, created_by_user_id, created_at) '
            'VALUES (%s, 1, %s::json, %s, %s, %s, %s, now()) '
            'ON CONFLICT (test_case_id, revision_no) DO NOTHING',
            (case_id, json.dumps(snapshot, ensure_ascii=False, default=str),
             'baseline', 'migration', '存量数据基线', case.get('created_by_user_id')),
        )
        version_id = str(uuid.uuid4())
        cur.execute(
            'INSERT INTO test_case_versions '
            '(id, test_case_id, version_name, revision_no, snapshot, note, created_by_user_id, created_at) '
            'VALUES (%s, %s, %s, 1, %s::json, %s, %s, now()) '
            'ON CONFLICT (test_case_id, version_name) DO NOTHING',
            (version_id, case_id, version_name,
             json.dumps(snapshot, ensure_ascii=False, default=str),
             '初始版本', case.get('created_by_user_id')),
        )
        cur.execute(
            'UPDATE test_cases SET current_revision_no=1, '
            'current_version_revision_no=1, current_version_name=%s '
            'WHERE id=%s AND (current_revision_no IS NULL OR current_revision_no=0)',
            (version_name, case_id),
        )
        cur.execute(
            'SELECT id FROM test_case_versions WHERE test_case_id=%s AND version_name=%s',
            (case_id, version_name),
        )
        row = cur.fetchone()
        if row is not None:
            cur.execute('UPDATE test_cases SET current_version_id=%s WHERE id=%s',
                        (row['id'], case_id))
        backfilled += 1
    print(f'[test_cases] 回填 {backfilled} 条用例基线（r1 + 初始版本）')


def main(dry_run=False):
    if parsed is None:
        print('未配置 DATABASE_URL / DATABASE_URI 环境变量', file=sys.stderr)
        return 1
    conn = psycopg2.connect(
        host=parsed.hostname, port=parsed.port or 5432,
        dbname=parsed.path.lstrip('/'),
        user=parsed.username, password=parsed.password,
    )
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                for table, create_sql, index_sql in (
                    ('test_case_revisions', CREATE_REVISIONS_SQL, CREATE_REVISIONS_INDEX_SQL),
                    ('test_case_versions', CREATE_VERSIONS_SQL, CREATE_VERSIONS_INDEX_SQL),
                ):
                    if _table_exists(cur, table):
                        print(f'[{table}] [SKIP] 表已存在')
                    else:
                        print(f'[{table}] [CREATE] 建表')
                        if not dry_run:
                            cur.execute(create_sql)
                            cur.execute(index_sql)

                for col, ddl in TEST_CASE_COLUMNS.items():
                    if _column_exists(cur, 'test_cases', col):
                        print(f'[test_cases.{col}] [SKIP] 列已存在')
                        continue
                    print(f'[test_cases.{col}] [ADD COLUMN] {ddl}')
                    if not dry_run:
                        cur.execute(f'ALTER TABLE test_cases ADD COLUMN {col} {ddl}')

                for col, ddl in TASK_CASE_COLUMNS.items():
                    if _column_exists(cur, 'task_case_relations', col):
                        print(f'[task_case_relations.{col}] [SKIP] 列已存在')
                        continue
                    print(f'[task_case_relations.{col}] [ADD COLUMN] {ddl}')
                    if not dry_run:
                        cur.execute(
                            f'ALTER TABLE task_case_relations ADD COLUMN {col} {ddl}'
                        )

                if not dry_run:
                    _backfill(cur, dry_run=False)
                else:
                    print('[backfill] dry-run 跳过数据写入')

        print('[DONE] 用例版本化迁移完成')
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    raise SystemExit(main(dry_run=args.dry_run))
