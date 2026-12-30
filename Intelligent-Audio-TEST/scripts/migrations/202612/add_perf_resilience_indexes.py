# -*- coding: utf-8 -*-
"""迁移脚本：列表查询排序/模糊检索性能索引（Perf P3）

背景（qa-perf 性能/韧性基线定位，2026-12-30 本地栈实测）：
- ``test_cases`` 列表默认查询 ``WHERE deleted = false ORDER BY created_at DESC,
  id ASC LIMIT 20`` 无可用排序索引 → 全表扫描 + top-N 排序（646 活跃行/宽 JSON
  列，pg_stat_statements 单次 20ms+，并发下明显放大），计数同样扫全表；
- ``test_tasks`` / ``test_reports`` 列表 ``deleted = false ORDER BY created_at
  DESC`` 依赖单列 created_at 索引 + 过滤 deleted，缺 (deleted, created_at, id)
  复合索引；
- 任务/用例/音频关键字搜索使用 ``LIKE '%kw%'`` / ``ILIKE '%kw%'``，无
  ``pg_trgm`` 扩展与 GIN 索引 → 必然 Seq Scan；
- 任务列表收藏标记按 ``favorites(entity_type, entity_id)`` 批量 IN 查询，
  仅有 (user_id, entity_type) 前缀索引可命中 → 全表扫描（seq_scan 995 次）。

新增索引（全部 ``CREATE INDEX CONCURRENTLY IF NOT EXISTS``，不阻塞写）：
    排序复合索引：
      idx_test_tasks_deleted_created_id   ON test_tasks (deleted, created_at DESC, id)
      idx_test_cases_deleted_created_id   ON test_cases (deleted, created_at DESC, id)
      idx_test_reports_deleted_created_id ON test_reports (deleted, created_at DESC, id)
      idx_favorites_type_entity           ON favorites (entity_type, entity_id)
    模糊检索（需 pg_trgm 扩展；局部索引 WHERE deleted = false）：
      idx_test_tasks_name_trgm           gin (name gin_trgm_ops)
      idx_test_tasks_description_trgm    gin (description gin_trgm_ops)
      idx_test_cases_name_trgm           gin (name gin_trgm_ops)
      idx_test_cases_description_trgm    gin (description gin_trgm_ops)
      idx_test_cases_id_trgm             gin (id gin_trgm_ops)
      idx_audios_name_trgm               gin (name gin_trgm_ops)
      idx_audios_original_filename_trgm  gin (original_filename gin_trgm_ops)

幂等与生产安全：
- 默认 dry-run 只打印待执行 DDL 与现状；``--apply`` 执行；
- autocommit 连接逐条执行 CONCURRENTLY（不能包在事务块里），失败不连带回滚；
- 索引已存在即 SKIP；CONCURRENTLY 中途失败遗留的 invalid 索引会被检出并
  打印需人工执行的 DROP 命令、以非零码退出（IF NOT EXISTS 不会自愈它）；
- ``pg_trgm`` 的 ``CREATE EXTENSION`` 需要超级用户/扩展权限：生产业务账号
  无权限时脚本打印 WARN 并**跳过 trgm 索引**（排序/收藏索引照常创建），
  由 DBA 用超级用户安装扩展后重跑本脚本即可补齐，不阻断引导链；
- ``--rollback --apply`` 只删本脚本创建的索引（不删扩展）。
- 说明：深分页仍为 OFFSET 分页（接口响应含 total/pages，改 keyset 会破坏
  页码语义与 API 兼容，本次不改；复合索引已让常规页走有序索引扫描）。
- 执行安全（必读）：
  * ``SET lock_timeout`` 默认 5s（环境变量 ``DB_MIGRATION_LOCK_TIMEOUT_MS``
    可覆盖）；业务繁忙库若 5s 内拿不到索引锁会按 lock_timeout 失败退出，
    建议低峰执行或先把该值调大（如 30000~60000）再重跑；本脚本每条 DDL 独立
    提交，已建成的索引不会回滚，失败后重跑幂等跳过。
  * 未设置 ``DATABASE_URL`` / ``DATABASE_URI`` 时脚本会**回落默认共享库连接串**
    （postgresql://...@localhost:5432/intelligent_audio_test）并打印 WARN；
    执行 ``--apply`` 前**必须显式指定目标库**（如 ``DATABASE_URL=postgresql://
    user:pass@host:5432/target_db python ... --apply``），避免误改共享/生产库。

用法：
    python scripts/migrations/202612/add_perf_resilience_indexes.py            # 预览
    python scripts/migrations/202612/add_perf_resilience_indexes.py --apply    # 执行
    python scripts/migrations/202612/add_perf_resilience_indexes.py --rollback --apply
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

_URL_ENV_EXPLICIT = bool(
    (os.environ.get('DATABASE_URL') or '').strip()
    or (os.environ.get('DATABASE_URI') or '').strip())
if not os.environ.get('DATABASE_URL'):
    os.environ['DATABASE_URL'] = os.environ.get(
        'DATABASE_URI',
        'postgresql://intelligent_audio_test:intelligent_audio_test666'
        '@localhost:5432/intelligent_audio_test')
_FALLBACK_DEFAULT_DB = (
    not _URL_ENV_EXPLICIT
    and 'intelligent_audio_test@localhost:5432/intelligent_audio_test'
    in os.environ.get('DATABASE_URL', ''))

EXTENSION = 'pg_trgm'

# (索引名, 表名, 建索引 DDL, 回滚 DDL, 是否依赖 pg_trgm)
INDEXES = (
    (
        'idx_test_tasks_deleted_created_id', 'test_tasks',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_tasks_deleted_created_id '
        'ON test_tasks (deleted, created_at DESC, id)',
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_tasks_deleted_created_id',
        False,
    ),
    (
        'idx_test_cases_deleted_created_id', 'test_cases',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_cases_deleted_created_id '
        'ON test_cases (deleted, created_at DESC, id)',
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_cases_deleted_created_id',
        False,
    ),
    (
        'idx_test_reports_deleted_created_id', 'test_reports',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_reports_deleted_created_id '
        'ON test_reports (deleted, created_at DESC, id)',
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_reports_deleted_created_id',
        False,
    ),
    (
        'idx_favorites_type_entity', 'favorites',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_favorites_type_entity '
        'ON favorites (entity_type, entity_id)',
        'DROP INDEX CONCURRENTLY IF EXISTS idx_favorites_type_entity',
        False,
    ),
    (
        'idx_test_tasks_name_trgm', 'test_tasks',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_tasks_name_trgm '
        "ON test_tasks USING gin (name gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_tasks_name_trgm',
        True,
    ),
    (
        'idx_test_tasks_description_trgm', 'test_tasks',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_tasks_description_trgm '
        "ON test_tasks USING gin (description gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_tasks_description_trgm',
        True,
    ),
    (
        'idx_test_cases_name_trgm', 'test_cases',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_cases_name_trgm '
        "ON test_cases USING gin (name gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_cases_name_trgm',
        True,
    ),
    (
        'idx_test_cases_description_trgm', 'test_cases',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_cases_description_trgm '
        "ON test_cases USING gin (description gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_cases_description_trgm',
        True,
    ),
    (
        'idx_test_cases_id_trgm', 'test_cases',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test_cases_id_trgm '
        "ON test_cases USING gin (id gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_test_cases_id_trgm',
        True,
    ),
    (
        'idx_audios_name_trgm', 'audios',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_audios_name_trgm '
        "ON audios USING gin (name gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_audios_name_trgm',
        True,
    ),
    (
        'idx_audios_original_filename_trgm', 'audios',
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_audios_original_filename_trgm '
        "ON audios USING gin (original_filename gin_trgm_ops) WHERE deleted = false",
        'DROP INDEX CONCURRENTLY IF EXISTS idx_audios_original_filename_trgm',
        True,
    ),
)


def _connect():
    parsed = urlparse(os.environ['DATABASE_URL'])
    conn = psycopg2.connect(
        host=parsed.hostname, port=parsed.port or 5432,
        dbname=parsed.path.lstrip('/'), user=parsed.username,
        password=parsed.password, application_name='migration_perf_indexes')
    conn.autocommit = True
    return conn


def _lock_timeout():
    raw = os.environ.get('DB_MIGRATION_LOCK_TIMEOUT_MS', '5000')
    try:
        ms = int(raw)
    except (TypeError, ValueError):
        ms = 5000
    return max(ms, 1000)


def _table_exists(cur, table):
    cur.execute('SELECT to_regclass(%s)', (table,))
    return cur.fetchone()[0] is not None


def _extension_installed(cur):
    cur.execute('SELECT 1 FROM pg_extension WHERE extname = %s', (EXTENSION,))
    return cur.fetchone() is not None


def _index_state(cur, name):
    """返回 None（不存在）或 {'valid': bool, 'ready': bool, 'def': str}。"""
    cur.execute(
        "SELECT i.indisvalid, i.indisready, pg_get_indexdef(i.indexrelid) "
        "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = %s", (name,))
    row = cur.fetchone()
    if row is None:
        return None
    return {'valid': bool(row[0]), 'ready': bool(row[1]), 'def': row[2]}


def _index_exists(cur, name):
    return _index_state(cur, name) is not None


def _precheck(cur):
    missing_table = False
    for name, table, _ddl, _rb, _trgm in INDEXES:
        if not _table_exists(cur, table):
            print(f'[SKIP] 表 {table} 不存在（空库请先 create_all）')
            missing_table = True
            continue
        state = _index_state(cur, name)
        if state is None:
            print(f'[INFO] {name}（{table}）: 不存在')
        else:
            flag = 'OK' if state['valid'] else 'INVALID（CONCURRENTLY 中途失败）'
            print(f'[INFO] {name}: {flag} :: {state["def"]}')
    if _extension_installed(cur):
        print(f'[INFO] 扩展 {EXTENSION}: 已安装')
    else:
        print(f'[INFO] 扩展 {EXTENSION}: 未安装（--apply 尝试 CREATE EXTENSION）')
    return not missing_table


def _invalid_indexes(cur):
    return [name for name, _t, _d, _r, _g in INDEXES
            if (_index_state(cur, name) or {}).get('valid') is False]


def _report_invalid(cur):
    invalid = _invalid_indexes(cur)
    if not invalid:
        return False
    for name in invalid:
        print(f'[FAIL] {name} 是 invalid 索引（上次 CONCURRENTLY 被中断），'
              'IF NOT EXISTS 会一直跳过它，索引永远无法生效。请先执行：')
        print(f'       DROP INDEX CONCURRENTLY IF EXISTS {name};')
        print('       然后重跑本脚本 --apply。')
    return True


def _rollback_statements(cur):
    stmts = []
    for name, _t, _ddl, drop_ddl, _trgm in INDEXES:
        if _index_exists(cur, name):
            stmts.append((name, drop_ddl))
    return stmts


def _apply(cur, dry_run, trgm_available):
    stmts = []
    skipped_trgm = []
    for name, table, ddl, _rb, is_trgm in INDEXES:
        if not _table_exists(cur, table):
            continue
        if _index_exists(cur, name):
            print(f'[SKIP] {name} 已存在')
            continue
        if is_trgm and not trgm_available:
            skipped_trgm.append(name)
            continue
        stmts.append((name, ddl))
    for name in skipped_trgm:
        print(f'[SKIP] {name}：缺少 {EXTENSION} 扩展（请 DBA 安装后重跑）')
    if not stmts:
        print('[SKIP] 结构已是目标后形态，无需执行')
        return 0
    for name, sql in stmts:
        print(f"[{'DRY' if dry_run else 'APPLY'}] {sql}")
    if dry_run:
        print('[DRY] 未执行；加 --apply 生效')
        return 0
    started = time.time()
    for name, sql in stmts:
        step = time.time()
        try:
            cur.execute(sql)
        except psycopg2.Error as exc:
            print(f'[FAIL] {name} 执行失败'
                  f'（pgcode={getattr(exc, "pgcode", None)}）：{exc}', flush=True)
            if _report_invalid(cur):
                return 2
            return 1
        print(f'[OK] {name} 完成（{time.time() - step:.2f}s）')
    print(f'[APPLY] 迁移完成，耗时 {time.time() - started:.2f}s')
    return 0


def _verify(cur):
    for name, _t, _ddl, _rb, _g in INDEXES:
        state = _index_state(cur, name)
        if state is None:
            print(f'[VERIFY] {name}: 不存在')
        else:
            print(f'[VERIFY] {name}: {"有效" if state["valid"] else "INVALID"} '
                  f':: {state["def"]}')


def main():
    ap = argparse.ArgumentParser(
        description='列表查询/模糊检索性能索引（Perf P3：排序复合索引 + pg_trgm GIN）')
    ap.add_argument('--apply', action='store_true',
                    help='执行（默认 dry-run 预览）')
    ap.add_argument('--rollback', action='store_true',
                    help='删除本脚本创建的索引（默认 dry-run，配 --apply 执行）')
    args = ap.parse_args()

    if _FALLBACK_DEFAULT_DB:
        print('[WARN] 未设置 DATABASE_URL / DATABASE_URI，回落默认共享库连接串 '
              'postgresql://***@localhost:5432/intelligent_audio_test；'
              '--apply 前请显式指定目标库！', flush=True)

    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(f"SET lock_timeout = '{_lock_timeout()}ms'")
        if not _precheck(cur):
            return 0
        if _report_invalid(cur):
            return 2

        if args.rollback:
            stmts = _rollback_statements(cur)
            if not stmts:
                print('[SKIP] 没有需要回滚的索引')
                return 0
            for name, sql in stmts:
                print(f"[{'DRY' if not args.apply else 'APPLY'}] {sql}")
            if not args.apply:
                print('[DRY] 未执行；加 --apply 生效')
                return 0
            for name, sql in stmts:
                try:
                    cur.execute(sql)
                    print(f'[OK] {name} 已删除')
                except psycopg2.Error as exc:
                    print(f'[FAIL] {name} 回滚失败：{exc}')
                    return 1
            return 0

        trgm_available = _extension_installed(cur)
        if not trgm_available:
            need_trgm = any(
                is_trgm and _table_exists(cur, table)
                and not _index_exists(cur, name)
                for name, table, _ddl, _rb, is_trgm in INDEXES)
            if need_trgm:
                if args.apply:
                    try:
                        cur.execute(f'CREATE EXTENSION IF NOT EXISTS {EXTENSION}')
                        print(f'[OK] 扩展 {EXTENSION} 已安装')
                        trgm_available = True
                    except psycopg2.Error as exc:
                        pgcode = getattr(exc, 'pgcode', None)
                        print(f'[WARN] 创建扩展 {EXTENSION} 失败（pgcode={pgcode}）：{exc}')
                        print(f'[WARN] 跳过 trgm 索引；请 DBA 用超级用户执行 '
                              f'CREATE EXTENSION IF NOT EXISTS {EXTENSION}; 后重跑本脚本')
                        trgm_available = False
                else:
                    print(f'[DRY] CREATE EXTENSION IF NOT EXISTS {EXTENSION}')
                    # dry-run 下按扩展可用展示 trgm 索引 DDL
                    trgm_available = True

        rc = _apply(cur, dry_run=not args.apply, trgm_available=trgm_available)
        if rc == 0 and args.apply:
            _verify(cur)
        return rc
    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(main())
