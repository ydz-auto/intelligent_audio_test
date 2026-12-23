# -*- coding: utf-8 -*-
"""迁移脚本：企业统一认证 UUID + 多工号登录账号表

背景：
- 企业统一认证 OAuth 回调返回用户 UUID（sub/user_id），一人一 UUID；
- 同一 UUID 可关联多个工号（工号即原登录账号，格式不固定，不校验）；
- 登录仍按账号（工号）+密码进行，UUID 对用户不可见；
- 新增 user_login_accounts 子表保存多个工号（账号/密码哈希），users 增加
  enterprise_uuid 唯一列标识隐藏身份。

DDL:
    ALTER TABLE users ADD COLUMN IF NOT EXISTS enterprise_uuid VARCHAR(64)
    CREATE UNIQUE INDEX IF NOT EXISTS uq_users_enterprise_uuid
        ON users (enterprise_uuid)
    CREATE TABLE IF NOT EXISTS user_login_accounts (
        id BIGSERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        account VARCHAR(100) NOT NULL,
        password_hash VARCHAR(255),
        created_at TIMESTAMP NOT NULL DEFAULT now(),
        updated_at TIMESTAMP NOT NULL DEFAULT now(),
        CONSTRAINT uq_user_login_account_account UNIQUE (account)
    )
    CREATE INDEX IF NOT EXISTS ix_user_login_accounts_user_id
        ON user_login_accounts (user_id)

数据回填（幂等）：
- 每个存量用户按 users.username/password_hash 补一条主登录账号行；
- 存量 OAuth 用户的 oauth_id 回填为 enterprise_uuid（仅唯一、无冲突时）。

用法:
    python scripts/migrations/202612/add_enterprise_uuid_login_accounts.py          # dry-run
    python scripts/migrations/202612/add_enterprise_uuid_login_accounts.py --apply  # 执行
"""
import argparse
import os

import psycopg2
from dotenv import load_dotenv

load_dotenv()

if not os.environ.get('DATABASE_URL'):
    os.environ['DATABASE_URL'] = os.environ.get(
        'DATABASE_URI',
        'postgresql://intelligent_audio_test:intelligent_audio_test666'
        '@localhost:5432/intelligent_audio_test')

USERS_TABLE = 'users'
ACCOUNTS_TABLE = 'user_login_accounts'
UUID_COLUMN = 'enterprise_uuid'
UUID_INDEX = 'uq_users_enterprise_uuid'
ACCOUNT_INDEX = 'ix_user_login_accounts_user_id'

ADD_COLUMN_SQL = (
    f"ALTER TABLE {USERS_TABLE} ADD COLUMN IF NOT EXISTS "
    f"{UUID_COLUMN} VARCHAR(64)"
)
CREATE_UUID_INDEX_SQL = (
    f"CREATE UNIQUE INDEX IF NOT EXISTS {UUID_INDEX} "
    f"ON {USERS_TABLE} ({UUID_COLUMN})"
)
CREATE_ACCOUNTS_SQL = f'''
CREATE TABLE IF NOT EXISTS {ACCOUNTS_TABLE} (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account VARCHAR(100) NOT NULL,
    password_hash VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_user_login_account_account UNIQUE (account)
)
'''
CREATE_ACCOUNTS_USER_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS {ACCOUNT_INDEX} "
    f"ON {ACCOUNTS_TABLE} (user_id)"
)

BACKFILL_ACCOUNTS_SQL = f'''
INSERT INTO {ACCOUNTS_TABLE} (user_id, account, password_hash)
SELECT u.id, u.username, u.password_hash
FROM {USERS_TABLE} u
WHERE u.username IS NOT NULL AND u.username <> ''
  AND NOT EXISTS (
      SELECT 1 FROM {ACCOUNTS_TABLE} a WHERE a.account = u.username
  )
ORDER BY u.id
ON CONFLICT (account) DO NOTHING
'''

BACKFILL_UUID_SQL = f'''
UPDATE {USERS_TABLE} u
SET {UUID_COLUMN} = u.oauth_id
WHERE (u.{UUID_COLUMN} IS NULL OR u.{UUID_COLUMN} = '')
  AND u.oauth_id IS NOT NULL AND u.oauth_id <> ''
  AND NOT EXISTS (
      SELECT 1 FROM {USERS_TABLE} x
      WHERE x.id <> u.id AND x.oauth_id = u.oauth_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM {USERS_TABLE} y
      WHERE y.id <> u.id AND y.{UUID_COLUMN} = u.oauth_id
  )
'''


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


def _run_ddl(cur, dry_run, sql, label):
    if dry_run:
        print(f'[DRY-RUN] {label}')
    else:
        print(f'[EXEC] {label}')
        cur.execute(sql)
        print(f'[DONE] {label}')


def migrate(dry_run=True):
    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = True
    cur = conn.cursor()

    if not _table_exists(cur, USERS_TABLE):
        print(f'[SKIP] {USERS_TABLE} 不存在（create_all 会按 ORM 元数据直接建表）')
        cur.close()
        conn.close()
        return

    # 1. users.enterprise_uuid 列 + 唯一索引
    if _column_exists(cur, USERS_TABLE, UUID_COLUMN):
        print(f'[SKIP] {USERS_TABLE}.{UUID_COLUMN} 已存在')
    else:
        _run_ddl(cur, dry_run, ADD_COLUMN_SQL,
                 f'{USERS_TABLE}.{UUID_COLUMN} 新增列')
    _run_ddl(cur, dry_run, CREATE_UUID_INDEX_SQL,
             f'{USERS_TABLE}.{UUID_COLUMN} 唯一索引')

    # 2. user_login_accounts 表 + 索引
    if _table_exists(cur, ACCOUNTS_TABLE):
        print(f'[SKIP] {ACCOUNTS_TABLE} 已存在')
    else:
        _run_ddl(cur, dry_run, CREATE_ACCOUNTS_SQL, f'{ACCOUNTS_TABLE} 建表')
    _run_ddl(cur, dry_run, CREATE_ACCOUNTS_USER_INDEX_SQL,
             f'{ACCOUNTS_TABLE}(user_id) 索引')

    # 3. 存量用户回填主登录账号（users.username/password_hash → 子表）
    if dry_run and not _table_exists(cur, ACCOUNTS_TABLE):
        print('[DRY-RUN] 待回填存量用户主登录账号行（表尚未创建）')
    else:
        cur.execute(f'''
            SELECT COUNT(*) FROM {USERS_TABLE} u
            WHERE u.username IS NOT NULL AND u.username <> ''
              AND NOT EXISTS (
                  SELECT 1 FROM {ACCOUNTS_TABLE} a
                  WHERE a.account = u.username
              )
        ''')
        pending = cur.fetchone()[0]
        if pending == 0:
            print(f'[SKIP] 无存量用户需要回填 {ACCOUNTS_TABLE}')
        elif dry_run:
            print(f'[DRY-RUN] 待回填 {pending} 个存量用户主登录账号')
        else:
            cur.execute(BACKFILL_ACCOUNTS_SQL)
            print(f'[DONE] 已回填 {cur.rowcount} 个存量用户主登录账号')

    # 4. 存量 OAuth 用户回填 enterprise_uuid（仅唯一、无冲突时）
    if dry_run and not _column_exists(cur, USERS_TABLE, UUID_COLUMN):
        print('[DRY-RUN] 待回填存量 OAuth 用户 enterprise_uuid（列尚未创建）')
    else:
        cur.execute(f'''
            SELECT COUNT(*) FROM {USERS_TABLE} u
            WHERE (u.{UUID_COLUMN} IS NULL OR u.{UUID_COLUMN} = '')
              AND u.oauth_id IS NOT NULL AND u.oauth_id <> ''
              AND NOT EXISTS (
                  SELECT 1 FROM {USERS_TABLE} x
                  WHERE x.id <> u.id AND x.oauth_id = u.oauth_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM {USERS_TABLE} y
                  WHERE y.id <> u.id AND y.{UUID_COLUMN} = u.oauth_id
              )
        ''')
        pending_uuid = cur.fetchone()[0]
        if pending_uuid == 0:
            print(f'[SKIP] 无存量 OAuth 用户需要回填 {UUID_COLUMN}')
        elif dry_run:
            print(f'[DRY-RUN] 待回填 {pending_uuid} 个存量 OAuth 用户 {UUID_COLUMN}')
        else:
            cur.execute(BACKFILL_UUID_SQL)
            print(f'[DONE] 已回填 {cur.rowcount} 个存量 OAuth 用户 {UUID_COLUMN}')

    cur.close()
    conn.close()


def main():
    parser = argparse.ArgumentParser(
        description='企业统一认证 UUID + 多工号登录账号表迁移')
    parser.add_argument('--dry-run', action='store_true', help='只检查不执行')
    parser.add_argument('--apply', action='store_true', help='真正执行 DDL/回填')
    args = parser.parse_args()
    # 默认 dry-run；引导链显式带 --apply
    migrate(dry_run=not args.apply or args.dry_run)


if __name__ == '__main__':
    main()
