# -*- coding: utf-8 -*-
"""迁移脚本：task_case_relations 新增 deleted 软删除列

背景（用例移除口径收敛）：
- 历史实现「移除用例」只把 ``error_message`` 盖写为「用例已被移除」做留痕，
  所有统计 / 列表 / 派发查询都靠比对这句中文文案判断是否已移除；
- 该口径脆弱：文案调整、其他错误信息覆盖、手工改库都会让移除行重新计数；
- 本脚本新增权威软删除标记 ``deleted``（默认 false），并把存量移除行回填为
  true。应用侧（shared/utils/status_utils.py::task_case_not_removed）以
  ``deleted = false`` 为准，同时兼容历史 error_message 标记（双保险）。

DDL:
    ALTER TABLE task_case_relations
        ADD COLUMN IF NOT EXISTS deleted BOOLEAN NOT NULL DEFAULT false
    -- 回填：历史遗留的「用例已被移除」行
    UPDATE task_case_relations SET deleted = true
     WHERE error_message = '用例已被移除' AND deleted = false

说明：
- PG 11+ 带常量默认值的 ADD COLUMN 不重写表，仅改元数据，锁窗口极短；
- 回填只命中 error_message 精确等于移除文案的未删行，重复执行为 0 行；
- 新建库由 create_all 按 ORM 元数据直接带出该列，本脚本为全 [SKIP]。

用法:
    python scripts/migrations/202612/add_task_case_deleted.py          # dry-run
    python scripts/migrations/202612/add_task_case_deleted.py --apply  # 执行
"""
import argparse
import os

import psycopg2

if not os.environ.get('DATABASE_URL'):
    os.environ['DATABASE_URL'] = os.environ.get(
        'DATABASE_URI',
        'postgresql://intelligent_audio_test:intelligent_audio_test666'
        '@localhost:5432/intelligent_audio_test')

TABLE = 'task_case_relations'
COLUMN = 'deleted'
COLUMN_TYPE = 'BOOLEAN NOT NULL DEFAULT false'
# 与 shared/utils/status_utils.py::REMOVED_CASE_MESSAGE 保持一致
REMOVED_CASE_MESSAGE = '用例已被移除'

ALTER_SQL = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}"
BACKFILL_SQL = (
    f"UPDATE {TABLE} SET {COLUMN} = true "
    f"WHERE error_message = %s AND {COLUMN} = false"
)


def _table_exists(cur, table):
    cur.execute("""
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = %s
    """, (table,))
    return cur.fetchone() is not None


def _column_exists(cur, table, column):
    cur.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table, column))
    return cur.fetchone() is not None


def migrate(dry_run=True):
    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = True
    cur = conn.cursor()

    if not _table_exists(cur, TABLE):
        print(f"[SKIP] {TABLE} 不存在（create_all 会按 ORM 元数据直接建出该列）")
        cur.close()
        conn.close()
        return

    if _column_exists(cur, TABLE, COLUMN):
        print(f"[SKIP] {TABLE}.{COLUMN} 已存在")
    elif dry_run:
        print(f"[DRY-RUN] {ALTER_SQL}")
    else:
        print(f"[EXEC] {ALTER_SQL}")
        cur.execute(ALTER_SQL)
        print(f"[DONE] {TABLE}.{COLUMN} 已添加")

    # 回填历史移除行（列刚建出或早已存在都执行；幂等）
    if dry_run and not _column_exists(cur, TABLE, COLUMN):
        print(f"[DRY-RUN] {BACKFILL_SQL}  -- 参数: ('{REMOVED_CASE_MESSAGE}',)")
    else:
        cur.execute(
            f"SELECT COUNT(*) FROM {TABLE} "
            f"WHERE error_message = %s AND {COLUMN} = false",
            (REMOVED_CASE_MESSAGE,),
        )
        pending = cur.fetchone()[0]
        if pending == 0:
            print("[SKIP] 无历史移除行需要回填")
        elif dry_run:
            print(f"[DRY-RUN] 待回填 {pending} 行（error_message='{REMOVED_CASE_MESSAGE}'）")
        else:
            cur.execute(BACKFILL_SQL, (REMOVED_CASE_MESSAGE,))
            print(f"[DONE] 已回填 {cur.rowcount} 行 {COLUMN}=true")

    cur.close()
    conn.close()


def main():
    parser = argparse.ArgumentParser(
        description='task_case_relations 新增 deleted 软删除列迁移')
    parser.add_argument('--dry-run', action='store_true', help='只检查不执行')
    parser.add_argument('--apply', action='store_true', help='真正执行 DDL/回填')
    args = parser.parse_args()
    # 默认 dry-run；引导链显式带 --apply
    migrate(dry_run=not args.apply or args.dry_run)


if __name__ == '__main__':
    main()
