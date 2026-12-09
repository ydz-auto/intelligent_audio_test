# -*- coding: utf-8 -*-
"""迁移脚本：test_results 新增 deleted 结果逻辑删除列（BOOLEAN）

背景：
- 用例库软删（test_cases.deleted=true）后，其历史 test_results 未打任何标记，
  候选 / 容器 / 报告仍会读到这些结果，出现「软删结果混进候选、容器、报告」；
- 现有 ``excluded`` 只表达「用户主动排除 / 重提取旧结果」，与「结果逻辑删除」
  语义不同，不能复用；
- 本脚本新增 ``deleted``（false=正常 true=已逻辑删除）。用例软删是结果逻辑删除
  的一种触发场景：软删用例时级联逻辑删除其历史结果，恢复用例时级联解除。
  应用侧读取统一过滤 deleted = false。

DDL:
    ALTER TABLE test_results
        ADD COLUMN IF NOT EXISTS deleted BOOLEAN NOT NULL DEFAULT FALSE
    -- 兼容历史已按 INTEGER 建出的列：原地转 BOOLEAN（0=false 1=true）
    UPDATE test_results SET deleted = TRUE
     WHERE deleted = FALSE
       AND test_case_id IN (SELECT id FROM test_cases WHERE deleted = TRUE)

说明：
- PG 11+ 带常量默认值的 ADD COLUMN 不重写表，仅改元数据，锁窗口极短；
- 列若已存在且为 INTEGER，会 ALTER COLUMN ... TYPE BOOLEAN USING (deleted <> 0)，
  幂等可重复执行；
- 回填幂等：重复执行为 0 行；新建库由 create_all 按 ORM 元数据直接带出该列，
  本脚本为全 [SKIP]。

用法:
    python scripts/migrations/202612/add_test_result_deleted.py          # dry-run
    python scripts/migrations/202612/add_test_result_deleted.py --apply  # 执行
"""
import argparse
import os

import psycopg2

if not os.environ.get('DATABASE_URL'):
    os.environ['DATABASE_URL'] = os.environ.get(
        'DATABASE_URI',
        'postgresql://intelligent_audio_test:intelligent_audio_test666'
        '@localhost:5432/intelligent_audio_test')

TABLE = 'test_results'
COLUMN = 'deleted'
COLUMN_TYPE = 'BOOLEAN NOT NULL DEFAULT FALSE'

ALTER_SQL = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}"
# 历史库可能已按 INTEGER 建出该列，需原地转 BOOLEAN（0=false / 1=true）
CONVERT_SQL = (
    f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} TYPE BOOLEAN "
    f"USING ({COLUMN} <> 0), ALTER COLUMN {COLUMN} SET DEFAULT FALSE, "
    f"ALTER COLUMN {COLUMN} SET NOT NULL"
)
BACKFILL_SQL = (
    f"UPDATE {TABLE} SET {COLUMN} = TRUE "
    f"WHERE {COLUMN} = FALSE AND test_case_id IN "
    f"(SELECT id FROM test_cases WHERE deleted = TRUE)"
)


def _table_exists(cur, table):
    cur.execute("""
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = %s
    """, (table,))
    return cur.fetchone() is not None


def _column_data_type(cur, table, column):
    cur.execute("""
        SELECT data_type FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table, column))
    row = cur.fetchone()
    return row[0] if row else None


def migrate(dry_run=True):
    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = True
    cur = conn.cursor()

    if not _table_exists(cur, TABLE):
        print(f"[SKIP] {TABLE} 不存在（create_all 会按 ORM 元数据直接建出该列）")
        cur.close()
        conn.close()
        return

    data_type = _column_data_type(cur, TABLE, COLUMN)
    if data_type is None:
        if dry_run:
            print(f"[DRY-RUN] {ALTER_SQL}")
        else:
            print(f"[EXEC] {ALTER_SQL}")
            cur.execute(ALTER_SQL)
            print(f"[DONE] {TABLE}.{COLUMN} 已添加（BOOLEAN）")
    elif data_type == 'boolean':
        print(f"[SKIP] {TABLE}.{COLUMN} 已存在且为 BOOLEAN")
    else:
        # 历史 INTEGER 列原地转 BOOLEAN
        if dry_run:
            print(f"[DRY-RUN] {CONVERT_SQL}")
        else:
            print(f"[EXEC] {CONVERT_SQL}")
            cur.execute(CONVERT_SQL)
            print(f"[DONE] {TABLE}.{COLUMN} 已从 {data_type} 转为 BOOLEAN")

    # 回填存量软删用例的历史结果（列刚建出或早已存在都执行；幂等）
    if dry_run and data_type is None:
        print(f"[DRY-RUN] {BACKFILL_SQL}")
    else:
        cur.execute(
            f"SELECT COUNT(*) FROM {TABLE} WHERE {COLUMN} = FALSE AND test_case_id IN "
            f"(SELECT id FROM test_cases WHERE deleted = TRUE)")
        pending = cur.fetchone()[0]
        if pending == 0:
            print("[SKIP] 无软删用例的历史结果需要回填")
        elif dry_run:
            print(f"[DRY-RUN] 待回填 {pending} 行（所属用例已软删）")
        else:
            cur.execute(BACKFILL_SQL)
            print(f"[DONE] 已回填 {cur.rowcount} 行 {COLUMN}=TRUE")

    cur.close()
    conn.close()


def main():
    parser = argparse.ArgumentParser(
        description='test_results 新增 deleted 结果逻辑删除列迁移（BOOLEAN）')
    parser.add_argument('--dry-run', action='store_true', help='只检查不执行')
    parser.add_argument('--apply', action='store_true', help='真正执行 DDL/回填')
    args = parser.parse_args()
    # 默认 dry-run；引导链显式带 --apply
    migrate(dry_run=not args.apply or args.dry_run)


if __name__ == '__main__':
    main()
