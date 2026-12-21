#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史结果评估 ASR 文本回填 STM/RTTM（统一能力的离线入口）。

新评估结果由 evaluation_service 评估完成写快照时自动调用
``shared.utils.eval_asr_timeline_backfill.backfill_result_payloads``；
本脚本用于历史数据（及已有报告快照）的一次性回填。

用法（容器内，如 evaluation_service / report_service）：
    python scripts/backfill_eval_asr_timeline.py --task-ids 550,549 --dry-run
    python scripts/backfill_eval_asr_timeline.py --result-ids 11619
    python scripts/backfill_eval_asr_timeline.py --all
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys

from shared.models.database import init_db, get_db_session
from shared.infrastructure.raw_payload_store import KIND_RESPONSE, raw_payload_store
from shared.utils.eval_asr_timeline_backfill import backfill_result_payloads


def _load_dim_result_rows(session, result_id):
    from sqlalchemy import text

    rows = session.execute(text(
        "SELECT dimension_id, round_number, api_raw_response::text AS raw, "
        "api_raw_response_uri AS uri, api_raw_response_sha256 AS sha "
        "FROM test_result_dimensions WHERE test_result_id=:rid"
    ), {'rid': result_id}).mappings().all()
    out = []
    for row in rows:
        payload = None
        raw = row['raw']
        if raw:
            try:
                payload = json.loads(raw)
            except Exception:
                payload = None
        elif row['uri'] and row['sha']:
            try:
                payload = raw_payload_store.load(KIND_RESPONSE, row['uri'], row['sha'])
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] result={result_id} dim={row['dimension_id']} 读取评估报文失败: {exc}")
        out.append({
            'dimension_id': row['dimension_id'],
            'round_number': row['round_number'],
            'api_raw_response': payload,
        })
    return out


def _update_report_snapshots(session, updates):
    """按结果 ID 的 param_code 更新报告用例快照 + 指针。"""
    if not updates:
        return 0
    from sqlalchemy import text
    from report_service.infrastructure.persistence import report_case_snapshot_store as snap_store

    snaps = session.execute(text(
        "SELECT DISTINCT s.sha256, s.payload_gz "
        "FROM report_case_snapshots s JOIN report_cases c ON c.snapshot_sha256=s.sha256"
    )).mappings().all()
    changed = 0
    for row in snaps:
        payload = json.loads(gzip.decompress(bytes(row['payload_gz'])).decode('utf-8'))
        items = payload.get('algorithm_results')
        if not isinstance(items, list):
            continue
        dirty = False
        for item in items:
            if not isinstance(item, dict):
                continue
            code = str(item.get('param_code') or '')
            match = re.search(r'(\d+)$', str(item.get('device') or ''))
            rid = int(match.group(1)) if match else None
            if rid not in updates:
                continue
            new_val = updates[rid].get(code)
            if new_val is not None and item.get('value') != new_val:
                item['value'] = new_val
                dirty = True
        if not dirty:
            continue
        ptr = snap_store.put(session, payload)
        res = session.execute(
            text("UPDATE report_cases SET snapshot_uri=:uri, snapshot_sha256=:sha, "
                 "snapshot_bytes=:b WHERE snapshot_sha256=:old"),
            {'uri': ptr.uri, 'sha': ptr.sha256, 'b': ptr.size_bytes, 'old': row['sha256']})
        changed += res.rowcount or 0
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description='评估 ASR 文本回填时间轴 STM/RTTM')
    parser.add_argument('--task-ids', default='', help='任务 ID，逗号分隔')
    parser.add_argument('--result-ids', default='', help='测试结果 ID，逗号分隔')
    parser.add_argument('--all', action='store_true', help='处理全部带 STM 的测试结果')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)

    init_db()
    session = get_db_session()
    from sqlalchemy import text

    if args.result_ids:
        result_ids = [int(x) for x in args.result_ids.split(',') if x.strip()]
    elif args.task_ids:
        task_ids = [int(x) for x in args.task_ids.split(',') if x.strip()]
        rows = session.execute(text(
            "SELECT id FROM test_results t WHERE t.task_id = ANY(:tids) "
            "AND jsonb_typeof(t.result_data::jsonb->'algorithm_results')='array' "
            "AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.result_data::jsonb->'algorithm_results') x "
            "WHERE x->>'param_code' LIKE 'stm_hyp%')"
        ), {'tids': task_ids}).scalars().all()
        result_ids = [int(x) for x in rows]
    elif args.all:
        rows = session.execute(text(
            "SELECT id FROM test_results t "
            "WHERE jsonb_typeof(t.result_data::jsonb->'algorithm_results')='array' "
            "AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.result_data::jsonb->'algorithm_results') x "
            "WHERE x->>'param_code' LIKE 'stm_hyp%')"
        )).scalars().all()
        result_ids = [int(x) for x in rows]
    else:
        parser.error('需要 --task-ids 或 --result-ids 或 --all')
        return 2

    updated = 0
    updates_by_result = {}
    for rid in result_ids:
        row = session.execute(text(
            "SELECT result_data::text AS rd, algorithm_result::text AS ar "
            "FROM test_results WHERE id=:i"), {'i': rid}).mappings().first()
        if not row or not row['rd']:
            continue
        result_data = json.loads(row['rd'])
        algo_result = json.loads(row['ar']) if row['ar'] else None
        dim_rows = _load_dim_result_rows(session, rid)
        changed = backfill_result_payloads(result_data, algo_result, dim_rows)
        if not changed:
            continue
        if args.dry_run:
            print(f"[DRY] result {rid} 可回填")
            continue
        session.execute(text(
            "UPDATE test_results SET result_data=CAST(:rd AS json), "
            "algorithm_result=CAST(:ar AS json) WHERE id=:id"), {
            'rd': json.dumps(result_data, ensure_ascii=False),
            'ar': json.dumps(algo_result, ensure_ascii=False) if algo_result is not None else None,
            'id': rid,
        })
        for item in result_data.get('algorithm_results') or []:
            if isinstance(item, dict):
                updates_by_result.setdefault(rid, {})[str(item.get('param_code') or '')] = item.get('value')
        updated += 1
        print(f"[OK] result {rid} 已回填")

    snapshot_cases = 0
    if not args.dry_run and updates_by_result:
        snapshot_cases = _update_report_snapshots(session, updates_by_result)
        session.commit()
    print(f'完成: results={len(result_ids)} updated={updated} report_cases={snapshot_cases}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
