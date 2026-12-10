# -*- coding: utf-8 -*-
"""迁移脚本：test_results.excluded 由 INTEGER 统一为 BOOLEAN

背景：
- INT-305 引入 ``excluded`` 时按 INTEGER 0/1 建模（同期 ``reviewed`` 也是 0/1），
  后加的 ``deleted`` 使用 BOOLEAN，同一张表两种标记风格并存；
- 本脚本把 ``excluded`` 统一为 ``BOOLEAN NOT NULL DEFAULT FALSE``，
  与 ``deleted`` 口径一致，读写统一用 true/false。

DDL:
    ALTER TABLE test_results ALTER COLUMN excluded DROP DEFAULT;
    ALTER TABLE test_results ALTER COLUMN excluded TYPE BOOLEAN
        USING (excluded <> 0);
    ALTER TABLE test_results ALTER COLUMN excluded SET DEFAULT FALSE;
    ALTER TABLE test_results ALTER COLUMN excluded SET NOT NULL;

说明：
- 列不存在（全新库由 create_all 按 ORM 元数据直接建出 BOOLEAN）→ SKIP；
- 已是 BOOLEAN → 只补齐 DEFAULT / NOT NULL / 注释，幂等；
- INTEGER → BOOLEAN 会重写 test_results 并自动重建依赖索引
  ``idx_test_results_excluded``，执行期间短暂持有排他锁，建议低峰执行；
- 默认 dry-run，引导链必须带 --apply。

用法:
    python scripts/migrations/202612/convert_test_result_excluded_boolean.py          # dry-run
    python scripts/migrations/202612/convert_test_result_excluded_boolean.py --apply  # 执行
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
COLUMN = 'excluded'
COMMENT = '结果排除标记 (false=正常 true=已排除，报告/聚合剔除)'

DROP_DEFAULT_SQL = (
    f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} DROP DEFAULT"
)
CONVERT_SQL = (
    f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} TYPE BOOLEAN "
    f"USING ({COLUMN} <> 0), ALTER COLUMN {COLUMN} SET DEFAULT FALSE, "
    f"ALTER COLUMN {COLUMN} SET NOT NULL"
)
NORMALIZE_SQL = (
    f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} SET DEFAULT FALSE, "
    f"ALTER COLUMN {COLUMN} SET NOT NULL"
)
COMMENT_SQL = f"COMMENT ON COLUMN {TABLE}.{COLUMN} IS '{COMMENT}'"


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
        print(f"[SKIP] {TABLE} 不存在（create_all 会按 ORM 元数据直接建出 BOOLEAN 列）")
        cur.close()
        conn.close()
        return

    data_type = _column_data_type(cur, TABLE, COLUMN)
    if data_type is None:
        print(f"[SKIP] {TABLE}.{COLUMN} 不存在（create_all 会按 ORM 元数据直接建出 BOOLEAN 列）")
    elif data_type == 'boolean':
        if dry_run:
            print(f"[DRY-RUN] {NORMALIZE_SQL}")
        else:
            print(f"[EXEC] {NORMALIZE_SQL}")
            cur.execute(NORMALIZE_SQL)
            print(f"[DONE] {TABLE}.{COLUMN} 已补齐 DEFAULT FALSE / NOT NULL")
    else:
        if dry_run:
            print(f"[DRY-RUN] {DROP_DEFAULT_SQL}")
            print(f"[DRY-RUN] {CONVERT_SQL}")
        else:
            # 旧默认值（0）无法自动转成 BOOLEAN，必须先 DROP DEFAULT 再改类型
            print(f"[EXEC] {DROP_DEFAULT_SQL}")
            cur.execute(DROP_DEFAULT_SQL)
            print(f"[EXEC] {CONVERT_SQL}")
            cur.execute(CONVERT_SQL)
            print(f"[DONE] {TABLE}.{COLUMN} 已从 {data_type} 转为 BOOLEAN")

    if dry_run:
        print(f"[DRY-RUN] {COMMENT_SQL}")
    else:
        cur.execute(COMMENT_SQL)

    cur.close()
    conn.close()


def main():
    parser = argparse.ArgumentParser(
        description='test_results.excluded 由 INTEGER 统一为 BOOLEAN 迁移')
    parser.add_argument('--dry-run', action='store_true', help='只检查不执行')
    parser.add_argument('--apply', action='store_true', help='真正执行 DDL')
    args = parser.parse_args()
    # 默认 dry-run；引导链显式带 --apply
    migrate(dry_run=not args.apply or args.dry_run)


if __name__ == '__main__':
    main()
