# -*- coding: utf-8 -*-
"""迁移脚本：设备型号 / ROM 版本 / 应用版本字段扩容

背景：
- 设备登记需要完整记录 应用名 / 设备型号 / ROM 版本，真实机型与 ROM 串
  （如 ``HarmonyOS 5.0.0.130(SP1C00E130R5P5)``）远超原 DDL 长度。
- ``devices.model`` 100 → 200；``devices.system_version`` 20 → 128；
  ``devices.app_version`` 20 → 128。
- ORM 定义见 device_service/infrastructure/persistence/models/device_models.py，
  随代码一起发布。

执行语义：
- 默认 dry-run：打印待执行 DDL 与当前列宽，不改库；
- ``--apply``：单事务执行（DDL 在 PostgreSQL 可事务化，失败整体回滚）；
- ``--rollback``：改回原宽度；改小前先检查存量超长行，有则拒绝并列出样例；
- 幂等：列宽已是目标宽度即 SKIP。

用法：
    python scripts/migrations/202611/widen_device_info_lengths.py            # 预览
    python scripts/migrations/202611/widen_device_info_lengths.py --apply    # 执行
    python scripts/migrations/202611/widen_device_info_lengths.py --rollback --apply
"""
import argparse
import os
import sys
import time
from urllib.parse import urlparse

import psycopg2

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if not os.environ.get('DATABASE_URL'):
    os.environ['DATABASE_URL'] = os.environ.get(
        'DATABASE_URI',
        'postgresql://intelligent_audio_test:intelligent_audio_test666'
        '@localhost:5432/intelligent_audio_test')

LOCK_TIMEOUT = '10s'
TABLE = 'devices'
# (列名, 目标宽度, 原宽度)
COLUMNS = (
    ('model', 200, 100),
    ('system_version', 128, 20),
    ('app_version', 128, 20),
)


def _connect():
    parsed = urlparse(os.environ['DATABASE_URL'])
    return psycopg2.connect(
        host=parsed.hostname, port=parsed.port or 5432,
        dbname=parsed.path.lstrip('/'), user=parsed.username,
        password=parsed.password, application_name='migration_device_info_lengths')


def _table_exists(cur):
    cur.execute(
        'SELECT 1 FROM information_schema.tables '
        'WHERE table_schema = current_schema() AND table_name = %s', (TABLE,))
    return cur.fetchone() is not None


def _column_length(cur, column):
    """列当前字符上限；列不存在返回 None。"""
    cur.execute(
        'SELECT character_maximum_length FROM information_schema.columns '
        'WHERE table_schema = current_schema() '
        'AND table_name = %s AND column_name = %s', (TABLE, column))
    row = cur.fetchone()
    return None if row is None else row[0]


def _too_long_count(cur, column, legacy_length):
    cur.execute(
        f'SELECT COUNT(*) FROM {TABLE} WHERE char_length({column}) > %s',
        (legacy_length,))
    return int(cur.fetchone()[0] or 0)


def _too_long_samples(cur, column, legacy_length, limit=5):
    cur.execute(
        f'SELECT id, {column} FROM {TABLE} WHERE char_length({column}) > %s '
        f'ORDER BY char_length({column}) DESC LIMIT %s', (legacy_length, limit))
    return cur.fetchall()


def _forward_statements(cur):
    stmts = []
    for column, target, _legacy in COLUMNS:
        current = _column_length(cur, column)
        if current is None:
            print(f'[SKIP] {TABLE}.{column} 不存在')
            continue
        if current >= target:
            print(f'[SKIP] {TABLE}.{column} 已是 VARCHAR({current})')
            continue
        stmts.append(
            (f'{TABLE}.{column}',
             f'ALTER TABLE {TABLE} ALTER COLUMN {column} TYPE VARCHAR({target})'))
    return stmts


def _rollback_statements(cur):
    stmts = []
    blocked = False
    for column, _target, legacy in COLUMNS:
        current = _column_length(cur, column)
        if current is None:
            print(f'[SKIP] {TABLE}.{column} 不存在')
            continue
        if current <= legacy:
            print(f'[SKIP] {TABLE}.{column} 已是 VARCHAR({current})')
            continue
        over = _too_long_count(cur, column, legacy)
        if over:
            blocked = True
            print(f'[FAIL] {TABLE}.{column} 有 {over} 行超过 {legacy} 字符，'
                  '回滚会失败或截断，已拒绝。样例：')
            for row_id, value in _too_long_samples(cur, column, legacy):
                print(f'       id={row_id} len={len(value)} value={value!r}')
            continue
        stmts.append(
            (f'{TABLE}.{column}',
             f'ALTER TABLE {TABLE} ALTER COLUMN {column} TYPE VARCHAR({legacy})'))
    if blocked:
        return None
    return stmts


def _precheck(cur):
    if not _table_exists(cur):
        print(f'[INFO] {TABLE}: 表不存在')
        return
    for column, _target, _legacy in COLUMNS:
        length = _column_length(cur, column)
        print(f'[INFO] {TABLE}.{column}: '
              f'{"列不存在" if length is None else f"VARCHAR({length})"}')
    try:
        cur.execute(f'SELECT COUNT(*) FROM {TABLE}')
        print(f'[INFO] {TABLE}: {int(cur.fetchone()[0] or 0)} 行')
    except psycopg2.Error:
        pass


def _run(apply, statements_factory, label):
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        stmts = statements_factory(cur)
        if stmts is None:
            conn.rollback()
            return 1
        if not conn.autocommit:
            conn.rollback()
        if not stmts:
            print(f'[SKIP] 结构已是{label}后形态，无需执行')
            return 0
        for name, sql in stmts:
            print(f"[{'DRY' if not apply else 'APPLY'}] {sql}")
        if not apply:
            print('[DRY] 未执行；加 --apply 生效')
            return 0

        started = time.time()
        try:
            cur.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
            for name, sql in stmts:
                cur.execute(sql)
                print(f'[OK] {name} 完成')
            conn.commit()
        except psycopg2.Error as exc:
            conn.rollback()
            print(f'[FAIL] {label}失败（pgcode={getattr(exc, "pgcode", None)}）：'
                  f'{exc}')
            return 1
        print(f'[APPLY] {label}完成，耗时 {time.time() - started:.2f}s')
        return 0
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description='设备型号/ROM 版本/应用版本字段扩容')
    ap.add_argument('--apply', action='store_true', help='执行（默认 dry-run 预览）')
    ap.add_argument('--rollback', action='store_true',
                    help='改回原宽度（默认 dry-run，配 --apply 执行）')
    args = ap.parse_args()

    conn = _connect()
    try:
        _precheck(conn.cursor())
    finally:
        conn.close()

    if args.rollback:
        return _run(args.apply, _rollback_statements, '回滚')
    return _run(args.apply, _forward_statements, '迁移')


if __name__ == '__main__':
    sys.exit(main())
