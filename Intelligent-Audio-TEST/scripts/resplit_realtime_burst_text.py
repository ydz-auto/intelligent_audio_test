#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史结果 STM/RTTM 多语音片段文本按片段时长拆分（一次性修复入口）。

API realtime 同一条回复被停顿切成多个 AI 语音片段时，旧逻辑每个片段都写入
整段回复文本，报告时间轴悬浮每段显示相同全文。本脚本按片段时长比例重新拆分
文本（与线上 ``RealtimeSessionExecutor._timeline_segments`` 同口径），并同步
更新报告用例快照与指针。

用法（容器内，如 api_test_service）：
    python scripts/resplit_realtime_burst_text.py --dry-run
    python scripts/resplit_realtime_burst_text.py --result-ids 11587
    python scripts/resplit_realtime_burst_text.py --all
"""
from __future__ import annotations

import argparse
import json
import sys

from shared.models.database import init_db, get_db_session
from shared.utils.timeline_text import split_text_by_durations


def _parse_stm(stm):
    """STM 文本 → (file_name, channel, segments)；解析失败返回 None。"""
    file_name = 'realtime_session'
    channel = '1'
    segments = []
    for raw_line in str(stm or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(' ', 5)
        if len(parts) < 6:
            continue
        try:
            start = float(parts[3])
            end = float(parts[4])
        except (TypeError, ValueError):
            continue
        file_name = parts[0]
        channel = parts[1]
        segments.append({
            'speaker': parts[2],
            'start': start,
            'end': end,
            'text': parts[5].strip(),
        })
    if not segments:
        return None
    return file_name, channel, segments


def _format_stm(file_name, channel, segments):
    lines = []
    for seg in segments:
        line = (f"{file_name} {channel} {seg['speaker']} "
                f"{seg['start']:.3f} {seg['end']:.3f} {seg['text']}")
        lines.append(line.rstrip())
    return '\n'.join(lines)


def _format_rttm(file_name, channel, segments):
    lines = []
    for seg in segments:
        dur = max(0.0, seg['end'] - seg['start'])
        line = (f"SPEAKER {file_name} {channel} {seg['start']:.3f} "
                f"{dur:.3f} <NA> <NA> {seg['speaker']} <NA> {seg['text']}")
        lines.append(line.rstrip())
    return '\n'.join(lines)


def resplit_stm(stm):
    """同文本的 AI 片段 → 按片段时长比例拆分文本，返回 (stm, rttm, changed)。

    STM 按时间排序，同一回复的多个 AI 片段之间可能夹着用户输入行（打断重叠），
    因此只在 AI 片段序列内判断连续同文本，不要求行号相邻。
    """
    parsed = _parse_stm(stm)
    if parsed is None:
        return None, None, False
    file_name, channel, segments = parsed
    changed = False
    ai_indexes = [idx for idx, seg in enumerate(segments)
                  if seg['speaker'] == 'ai' and seg['text']]
    pos = 0
    while pos < len(ai_indexes):
        first = segments[ai_indexes[pos]]
        end_pos = pos + 1
        while (end_pos < len(ai_indexes)
               and segments[ai_indexes[end_pos]]['text'] == first['text']):
            end_pos += 1
        group = ai_indexes[pos:end_pos]
        if len(group) > 1:
            durations = [segments[idx]['end'] - segments[idx]['start'] for idx in group]
            parts = split_text_by_durations(first['text'], durations)
            if parts != [segments[idx]['text'] for idx in group]:
                for idx, part in zip(group, parts):
                    segments[idx]['text'] = part
                changed = True
        pos = end_pos
    if not changed:
        return None, None, False
    return (_format_stm(file_name, channel, segments),
            _format_rttm(file_name, channel, segments), True)


def main(argv=None):
    parser = argparse.ArgumentParser(description='按语音片段时长拆分 STM/RTTM 回复文本')
    parser.add_argument('--result-ids', default='', help='测试结果 ID，逗号分隔')
    parser.add_argument('--all', action='store_true', help='处理全部含 STM 的测试结果')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)

    init_db()
    session = get_db_session()
    from sqlalchemy import text

    if args.result_ids:
        result_ids = [int(x) for x in args.result_ids.split(',') if x.strip()]
    elif args.all:
        rows = session.execute(text(
            "SELECT id FROM test_results WHERE result_data::text LIKE '%realtime_session%' "
            "ORDER BY id"
        )).scalars().all()
        result_ids = [int(x) for x in rows]
    else:
        parser.error('需要 --result-ids 或 --all')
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
        items = result_data.get('algorithm_results')
        stm = ''
        if algo_result and isinstance(algo_result, dict):
            stm = str(algo_result.get('stm_hyp') or '')
        if not stm and isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get('param_code') == 'stm_hyp':
                    stm = str(item.get('value') or '')
                    break
        if 'realtime_session' not in stm:
            continue
        new_stm, new_rttm, changed = resplit_stm(stm)
        if not changed:
            continue
        if args.dry_run:
            print(f"[DRY] result {rid} 可拆分: {new_stm.splitlines()[:2]}")
            continue
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get('param_code') == 'stm_hyp':
                    item['value'] = new_stm
                elif item.get('param_code') == 'rttm_hyp':
                    item['value'] = new_rttm
        if isinstance(algo_result, dict):
            if 'stm_hyp' in algo_result:
                algo_result['stm_hyp'] = new_stm
            if 'rttm_hyp' in algo_result:
                algo_result['rttm_hyp'] = new_rttm
        session.execute(text(
            "UPDATE test_results SET result_data=CAST(:rd AS json), "
            "algorithm_result=CAST(:ar AS json) WHERE id=:id"), {
            'rd': json.dumps(result_data, ensure_ascii=False),
            'ar': json.dumps(algo_result, ensure_ascii=False) if algo_result is not None else None,
            'id': rid,
        })
        updates_by_result[rid] = {'stm_hyp': new_stm, 'rttm_hyp': new_rttm}
        updated += 1
        print(f"[OK] result {rid} 已拆分")

    snapshot_cases = 0
    if not args.dry_run and updates_by_result:
        from backfill_eval_asr_timeline import _update_report_snapshots
        snapshot_cases = _update_report_snapshots(session, updates_by_result)
        session.commit()
    print(f'完成: results={len(result_ids)} updated={updated} report_cases={snapshot_cases}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
