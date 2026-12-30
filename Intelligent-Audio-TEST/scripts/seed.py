# -*- coding: utf-8 -*-
"""统一配置种子（替代 scripts/migrations 下原 19 个 seed_*.py）。

数据源：``scripts/seed_data.json`` —— 从本机 Docker 库只读导出的**活跃**配置与
环境数据（RBAC / 用户 / 算法参数 / 评估维度 / 参数策略 / 系统选项 / 实验室与设备），
软删行（deleted=true）与其挂载的评估参数不导出。

行为：
  - 按「自然键」幂等 upsert：命中已有行则 UPDATE（不新增），未命中才 INSERT；
    从不 DELETE，库里多出来的行不会被清理。
  - 引用一律按自然键重新解析（维度 / 角色 / 设备 / API / 策略…），不写死 id，
    全新库与存量库都能跑。
  - 软删同键行会被复活（deleted 置回 false），与旧种子口径一致。
  - 脱敏列（users 密码哈希 / 邮箱 / oauth_*、apis.meta / api_endpoints）**只在
    INSERT 时写**，UPDATE 时不动 —— 重跑不会抹掉库里已有的真实凭据。
  - 全程单事务，任一步失败整体回滚。
  - JSON/JSONB 列按目标库列类型统一 json.dumps 序列化写入（psycopg2 不适配
    dict/list，bool/int 直传 JSON 列会报 DatatypeMismatch）；普通列按原类型写入。

用法：
    python scripts/seed.py                        # 预览（只读，不写库）
    python scripts/seed.py --apply                # 执行
    python scripts/seed.py --apply --only rbac    # 只跑指定段（逗号分隔）

连接串取环境变量 ``DATABASE_URI``（兼容 ``DATABASE_URL``），未设置直接失败，
避免误连默认库。

段（``--only``）：rbac / users / system / algorithm / evaluation / profiles / environment
"""
import argparse
import json
import os
import sys

import psycopg2

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seed_data.json')
SCHEMA = 'public'

# 审计列：快照里保留原值，写入时按 users 的自然键重新解析
AUDIT_USER_COLUMNS = ('created_by_user_id', 'updated_by_user_id')
TIMESTAMP_COLUMNS = ('created_at', 'updated_at')


class Spec:
    """单表的写入规格。"""

    def __init__(self, table, section, key, fks=None, deferred=None,
                 insert_only=(), soft_delete='deleted', self_parent=None):
        self.table = table
        self.section = section
        self.key = tuple(key)
        self.fks = dict(fks or {})
        # 循环引用列：先不写，全部表处理完再按 id 回填
        self.deferred = dict(deferred or {})
        self.insert_only = tuple(insert_only)
        # 软删列名（'deleted' / 'is_deleted' / None=无软删）
        self.soft_delete = soft_delete
        # 自引用列：按层级先父后子处理
        self.self_parent = self_parent


# 处理顺序即依赖顺序：被引用表在前。
SPECS = [
    # ── RBAC ──
    Spec('permissions', 'rbac', key=('name',), soft_delete=None),
    Spec('roles', 'rbac', key=('name',), soft_delete=None),
    Spec('role_permissions', 'rbac', key=('role_id', 'permission_id'),
         fks={'role_id': 'roles', 'permission_id': 'permissions'}, soft_delete=None),
    # ── 用户（密码哈希 / 邮箱等脱敏列只在 INSERT 时写）──
    Spec('users', 'users', key=('username',), fks={'role_id': 'roles'},
         insert_only=('password_hash', 'email', 'oauth_provider', 'oauth_id',
                      'oauth_unionid', 'oauth_nickname', 'oauth_avatar_url'),
         soft_delete=None),
    # ── 系统选项 ──
    Spec('system_options', 'system', key=('key',), soft_delete=None),
    Spec('languages', 'system', key=('code',)),
    Spec('custom_oauth_providers', 'system', key=('slug',), soft_delete=None),
    Spec('tag_categories', 'system', key=('name',)),
    Spec('benchmark_metric_mappings', 'system', key=('dimension_name', 'metric_code'),
         soft_delete=None),
    # ── 算法定义 ──
    Spec('algorithm_groups', 'algorithm', key=('name',)),
    Spec('algorithm_definitions', 'algorithm', key=('type',),
         fks={'group_id': 'algorithm_groups'}),
    # ── 实验室 / 设备 / API ──
    Spec('laboratories', 'environment', key=('code',)),
    Spec('devices', 'environment', key=('name', 'keywords'),
         fks={'lab_id': 'laboratories'}),
    Spec('apis', 'environment', key=('name', 'vendor'),
         deferred={'rms_spl_mapping_id': 'api_rms_spl_mappings'},
         insert_only=('meta', 'api_endpoints')),
    Spec('api_rms_spl_mappings', 'environment', key=('name',), fks={'api_id': 'apis'}),
    Spec('playback_devices', 'environment', key=('device_unique_id', 'channel_index'),
         fks={'lab_id': 'laboratories'},
         deferred={'current_spl_mapping_id': 'spl_mappings'},
         soft_delete='is_deleted'),
    Spec('spl_mappings', 'environment', key=('name',),
         fks={'device_id': 'playback_devices'}),
    Spec('playback_speaker_groups', 'environment', key=('name',), soft_delete=None),
    Spec('playback_speaker_group_items', 'environment', key=('group_id', 'lab_id'),
         fks={'group_id': 'playback_speaker_groups', 'lab_id': 'laboratories',
              'playback_device_id': 'playback_devices'}, soft_delete=None),
    # ── 评估域 ──
    Spec('categories', 'evaluation', key=('name',)),
    Spec('dimensions', 'evaluation', key=('name', 'task_type_code', 'parent_dimension_id'),
         fks={'category_id': 'categories', 'parent_dimension_id': 'dimensions'},
         self_parent='parent_dimension_id'),
    Spec('evaluation_dimension_params', 'evaluation',
         key=('dimension_id', 'param_code', 'param_direction'),
         fks={'dimension_id': 'dimensions'}),
    Spec('algorithm_dimension_relations', 'evaluation',
         key=('algorithm_type', 'dimension_id'), fks={'dimension_id': 'dimensions'}),
    Spec('param_mappings', 'evaluation',
         key=('algorithm_type', 'source', 'source_param', 'dimension_id',
              'api_id', 'device_id'),
         fks={'dimension_id': 'dimensions', 'api_id': 'apis', 'device_id': 'devices'}),
    Spec('evaluation_strategies', 'evaluation', key=('id',)),
    # ── 算法参数 ──
    Spec('algorithm_api_params', 'algorithm',
         key=('algorithm_type', 'param_code', 'direction', 'api_id'),
         fks={'api_id': 'apis'}),
    Spec('algorithm_device_params', 'algorithm',
         key=('algorithm_type', 'param_code', 'direction', 'device_id'),
         fks={'device_id': 'devices'}),
    Spec('algorithm_reference_params', 'algorithm', key=('algorithm_type', 'code')),
    Spec('case_algorithm_params', 'algorithm', key=('algorithm_type', 'param_code')),
    # ── 参数策略与绑定 ──
    Spec('param_profiles', 'profiles', key=('scope', 'algorithm_type', 'name'),
         deferred={'cloned_from': 'param_profiles'}),
    Spec('param_profile_params', 'profiles', key=('profile_id', 'param_code', 'direction'),
         fks={'profile_id': 'param_profiles'}),
    Spec('param_profile_mappings', 'profiles',
         key=('profile_id', 'source', 'source_param', 'dimension_id'),
         fks={'profile_id': 'param_profiles', 'dimension_id': 'dimensions'}),
    Spec('api_param_bindings', 'profiles', key=('api_id',),
         fks={'api_id': 'apis', 'profile_id': 'param_profiles'}),
    Spec('device_param_bindings', 'profiles', key=('device_id',),
         fks={'device_id': 'devices', 'profile_id': 'param_profiles'}),
]

SECTIONS = sorted({spec.section for spec in SPECS})


def load_data():
    with open(DATA_FILE, encoding='utf-8') as fh:
        return json.load(fh)


def table_columns(cur, table):
    """目标库该表的列名 → 是否可空（缺表返回空 dict）。"""
    cur.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s", (SCHEMA, table))
    return {name: nullable == 'YES' for name, nullable in cur.fetchall()}


def table_json_columns(cur, table):
    """目标库该表的 JSON/JSONB 列名集合（缺表或无 JSON 列返回空 set）。"""
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s "
        "AND data_type IN ('json', 'jsonb')", (SCHEMA, table))
    return {row[0] for row in cur.fetchall()}


def encode_value(value, is_json_column):
    """按目标列类型编码写入值。

    JSON/JSONB 列：None 保持 SQL NULL，其余一律 json.dumps（bool → true/false、
    int → 数字、str → JSON 字符串、dict/list → JSON 对象/数组）；普通列原样返回。
    """
    if value is None or not is_json_column:
        return value
    return json.dumps(value, ensure_ascii=False)


def order_rows(spec, rows):
    """自引用表按层级排序，保证父行先处理。"""
    if not spec.self_parent:
        return rows
    parent_col = spec.self_parent
    by_id = {row['id']: row for row in rows}
    depth_cache = {}

    def depth(row, seen=()):
        rid = row['id']
        if rid in depth_cache:
            return depth_cache[rid]
        parent = row.get(parent_col)
        if parent is None or parent not in by_id or parent in seen:
            value = 0
        else:
            value = depth(by_id[parent], seen + (rid,)) + 1
        depth_cache[rid] = value
        return value

    return sorted(rows, key=lambda row: (depth(row), row['id']))


def find_existing(cur, spec, cols, key_values):
    """按自然键找已有行：优先命中未软删的行，其次软删行（复活）。

    无 id 列的表（如 system_options）只判断存在性，更新时按自然键定位。
    """
    predicates = [f'"{col}" IS NOT DISTINCT FROM %s' for col in spec.key]
    params = [key_values[col] for col in spec.key]
    select = 'id' if 'id' in cols else '1'
    sql_text = f'SELECT {select} FROM {SCHEMA}."{spec.table}" WHERE ' + ' AND '.join(predicates)
    if 'id' in cols:
        if spec.soft_delete == 'deleted':
            sql_text += ' ORDER BY (deleted IS TRUE) ASC, id ASC'
        elif spec.soft_delete == 'is_deleted':
            sql_text += ' ORDER BY (is_deleted <> 0) ASC, id ASC'
        else:
            sql_text += ' ORDER BY id ASC'
    sql_text += ' LIMIT 1'
    cur.execute(sql_text, params)
    row = cur.fetchone()
    return row[0] if row else None


def do_insert(cur, spec, cols, values):
    names = list(values)
    params = [values[col] for col in names]
    extra = [ts for ts in TIMESTAMP_COLUMNS if ts in cols and ts not in values]
    parts = [f'"{col}"' for col in names] + [f'"{ts}"' for ts in extra]
    marks = ['%s'] * len(names) + ['NOW()'] * len(extra)
    sql_text = (f'INSERT INTO {SCHEMA}."{spec.table}" ({", ".join(parts)}) '
                f'VALUES ({", ".join(marks)})')
    if 'id' in cols and 'id' not in spec.key:
        sql_text += ' RETURNING id'
        cur.execute(sql_text, params)
        return cur.fetchone()[0]
    if 'id' in cols:
        cur.execute(sql_text, params)
        return values['id']
    cur.execute(sql_text, params)
    return None


def do_update(cur, spec, cols, values, existing_id):
    """UPDATE 已有行：脱敏列（insert_only）与循环引用列（deferred）不动。"""
    updatable = {col: val for col, val in values.items() if col not in spec.insert_only}
    if not updatable:
        return
    sets = [f'"{col}" = %s' for col in updatable]
    params = [updatable[col] for col in updatable]
    if 'updated_at' in cols and 'updated_at' not in updatable:
        sets.append('"updated_at" = NOW()')
    if 'id' in cols:
        where, where_params = 'id = %s', [existing_id]
    else:
        where = ' AND '.join(f'"{col}" IS NOT DISTINCT FROM %s' for col in spec.key)
        where_params = [values[col] for col in spec.key]
    cur.execute(f'UPDATE {SCHEMA}."{spec.table}" SET {", ".join(sets)} WHERE {where}',
                params + where_params)


def run(cur, data, sections, apply):
    tables = data['tables']
    idmap = {}
    deferred_rows = []
    warnings = {}
    stats = {}

    def warn(key, message):
        entry = warnings.setdefault(key, [0, message])
        entry[0] += 1

    for spec in SPECS:
        if sections and spec.section not in sections:
            continue
        rows = tables.get(spec.table)
        if not rows:
            continue
        cols = table_columns(cur, spec.table)
        if not cols:
            warn((spec.table, 'missing'), f'{spec.table}: 目标库缺表，整表跳过')
            continue
        json_cols = table_json_columns(cur, spec.table)
        idmap.setdefault(spec.table, {})
        counter = stats.setdefault(spec.table, {'rows': 0, 'insert': 0, 'update': 0, 'skip': 0})

        for row in order_rows(spec, rows):
            counter['rows'] += 1
            values = {}
            dropped = False
            for col, val in row.items():
                if col not in cols:
                    continue
                if col == 'id' and col not in spec.key:
                    continue
                if col in spec.deferred:
                    continue
                ref = spec.fks.get(col)
                if ref is None and col in AUDIT_USER_COLUMNS:
                    ref = 'users'
                if ref is not None and val is not None:
                    resolved = idmap.get(ref, {}).get(val)
                    if resolved is None:
                        if col in spec.key and not cols[col]:
                            warn((spec.table, col, ref, 'skip'),
                                 f'{spec.table}: 必填引用 {col}→{ref} 解析不到，整行跳过'
                                 f'（首例快照 id={val}）')
                            dropped = True
                            break
                        warn((spec.table, col, ref, 'null'),
                             f'{spec.table}: 引用 {col}→{ref} 解析不到，写 NULL'
                             f'（首例快照 id={val}）')
                        val = None
                    else:
                        val = resolved
                values[col] = encode_value(val, col in json_cols)
            if dropped:
                counter['skip'] += 1
                continue

            key_values = {col: values.get(col) for col in spec.key}
            existing_id = find_existing(cur, spec, cols, key_values)
            row_id = row.get('id')

            if existing_id is not None:
                counter['update'] += 1
                new_id = existing_id
                if apply:
                    do_update(cur, spec, cols, values, existing_id)
            else:
                counter['insert'] += 1
                # 预览模式拿不到新 id，用快照 id 占位，仅用于判断引用能否解析
                new_id = do_insert(cur, spec, cols, values) if apply else row_id

            if 'id' in cols and row_id is not None:
                idmap[spec.table][row_id] = new_id
            if spec.deferred:
                originals = {col: row.get(col) for col in spec.deferred
                             if row.get(col) is not None}
                if originals:
                    deferred_rows.append((spec, cols, new_id, originals, row_id))

    # ── 循环引用列回填 ──
    patched = 0
    for spec, cols, new_id, originals, row_id in deferred_rows:
        for col, orig in originals.items():
            resolved = idmap.get(spec.deferred[col], {}).get(orig)
            if resolved is None:
                warn((spec.table, col, spec.deferred[col], 'deferred'),
                     f'{spec.table}: 延迟引用 {col}→{spec.deferred[col]} 解析不到，保持 NULL'
                     f'（首例快照 id={orig}）')
                continue
            patched += 1
            if not apply or new_id is None:
                continue
            sets = f'"{col}" = %s'
            if 'updated_at' in cols:
                sets += ', "updated_at" = NOW()'
            cur.execute(f'UPDATE {SCHEMA}."{spec.table}" SET {sets} WHERE id = %s',
                        (resolved, new_id))

    return stats, patched, warnings


def main():
    parser = argparse.ArgumentParser(description='统一配置种子（幂等 upsert）')
    parser.add_argument('--apply', action='store_true', help='真正写入（默认只预览）')
    parser.add_argument('--only', default='', help=f'只跑指定段，逗号分隔：{", ".join(SECTIONS)}')
    args = parser.parse_args()

    sections = {s.strip() for s in args.only.split(',') if s.strip()}
    unknown = sections - set(SECTIONS)
    if unknown:
        print(f'未知段: {sorted(unknown)}（可选: {SECTIONS}）', file=sys.stderr)
        return 2

    uri = os.environ.get('DATABASE_URI') or os.environ.get('DATABASE_URL')
    if not uri:
        print('未设置 DATABASE_URI / DATABASE_URL，拒绝连接默认库', file=sys.stderr)
        return 2

    data = load_data()
    meta = data.get('meta', {})
    print('=' * 68)
    print('统一配置种子 scripts/seed.py')
    print(f'模式: {"执行 (--apply)" if args.apply else "预览（只读）"}')
    print(f'目标库: {uri.split("@")[-1]}')
    print(f'数据源: {meta.get("source", DATA_FILE)}  快照时间: {meta.get("snapshot_at", "?")}')
    print(f'段: {", ".join(sorted(sections)) if sections else "全部"}')
    print('=' * 68)

    conn = psycopg2.connect(uri)
    conn.autocommit = False
    try:
        if not args.apply:
            conn.set_session(readonly=True)
        with conn.cursor() as cur:
            stats, patched, warnings = run(cur, data, sections, args.apply)
        if args.apply:
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f'{"表":34s} {"行":>5s} {"新增":>5s} {"更新":>5s} {"跳过":>5s}')
    for table, counter in stats.items():
        print(f'{table:34s} {counter["rows"]:5d} {counter["insert"]:5d} '
              f'{counter["update"]:5d} {counter["skip"]:5d}')
    total_rows = sum(c['rows'] for c in stats.values())
    total_insert = sum(c['insert'] for c in stats.values())
    total_update = sum(c['update'] for c in stats.values())
    print(f'{"合计":34s} {total_rows:5d} {total_insert:5d} {total_update:5d}')
    print(f'延迟引用回填: {patched} 处')
    if warnings:
        total = sum(count for count, _ in warnings.values())
        print(f'\n告警 {total} 处（{len(warnings)} 类）:')
        for count, message in warnings.values():
            print(f'  - {message} ×{count}')
    if not args.apply:
        print('\n预览完成（未写库）。加 --apply 执行。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
