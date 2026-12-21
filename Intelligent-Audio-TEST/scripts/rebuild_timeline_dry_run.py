# -*- coding: utf-8 -*-
"""Realtime 会话时间轴离线重建 —— dry-run 工具（INT-541）。

用途：不重跑用例、不调用厂商模型，只读取执行机冷存 ``rounds_detail.json``
中的原始音频增量到达时刻，按线上 ``_plan_paced_chunks`` 规则重建 AI 轨，
并与旧时间轴音频做时长/字节/停顿对比。默认只读 + 输出报告，不覆盖任何对象。

运行位置：必须在 ``api_test_service`` 容器内运行（需要线上函数、DB 与 OSS 配置）：

    docker cp scripts/rebuild_timeline_dry_run.py \
        intelligent-audio-test-api_test_service-1:/app/scripts/
    docker exec intelligent-audio-test-api_test_service-1 \
        python /app/scripts/rebuild_timeline_dry_run.py --task-ids 547 --limit 20

常用参数：
    --task-ids 547,541      必填，逗号分隔任务 ID
    --case-ids ...          可选，只处理指定用例
    --limit N               每个任务最多处理 N 条
    --write-wav             额外把重建结果写入 out-dir（默认不写）
    --apply                 备份旧对象后同名覆盖到 OSS（仅处理有差异用例）
    --apply-all             与 --apply 连用：无差异用例也覆盖
    --only-affected         报告/落盘只保留与旧轨有差异的用例
    --out-dir PATH          报告与 wav 输出目录

判定口径：
    - 重建后 AI 轨总时长必须与用户轨一致（±1 帧）；
    - ``chunk_bytes`` 必须等于原始事件解码字节总和（音频不丢）；
    - 无停顿用例重建结果应与旧轨逐字节相同（回归安全网）；
    - 有停顿用例报告内部静音段数量与时长，供人工/ASR 复核。
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import sys
import time
import wave
from datetime import datetime, timezone

# 线上落位函数必须复用，不能另写一份（避免离线与上线结果漂移）
def _load_planner():
    from api_test_service.core.realtime_session_executor import _plan_paced_chunks
    return _plan_paced_chunks


def _load_db_session():
    """容器内服务已初始化连接池；独立脚本首次运行时补一次 init_db。"""
    from shared.models import database
    if database.get_engine() is None:
        database.init_db()
    return database.get_db_session()


def _json_obj(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _storage_root():
    return (os.environ.get('STORAGE_LOCAL_ROOT')
            or os.environ.get('LOCAL_STORAGE_ROOT')
            or '/app/storage/static')


def _detail_path(task_id, case_id):
    return os.path.join(_storage_root(), 'case_result', str(task_id),
                        str(case_id), 'api', 'rounds_detail.json')


def _decode_audio_event(event):
    """原始事件 → PCM 字节；兼容文本 delta 与二进制帧两种形态。"""
    etype = str(event.get('type') or '')
    payload = event.get('delta') or event.get('data') or ''
    if not payload:
        return b''
    if etype in ('response.audio.delta', 'ai_audio_delta', 'binary'):
        try:
            return base64.b64decode(payload)
        except Exception:
            return b''
    return b''


def _round_chunks(round_obj):
    """本轮音频增量：[(ts, pcm_bytes)]，按到达时刻稳定排序。"""
    chunks = []
    for event in round_obj.get('raw_events') or []:
        pcm = _decode_audio_event(event)
        if not pcm:
            continue
        ts = event.get('ts')
        if ts is None:
            continue
        chunks.append((float(ts), pcm))
    chunks.sort(key=lambda item: item[0])
    return chunks


def _wav_payload(raw):
    """WAV bytes → (params, data payload)；解析失败返回 (None, None)。"""
    try:
        with wave.open(io.BytesIO(raw), 'rb') as reader:
            params = {
                'rate': reader.getframerate(),
                'frames': reader.getnframes(),
                'channels': reader.getnchannels(),
                'sampwidth': reader.getsampwidth(),
            }
            return params, reader.readframes(params['frames'])
    except Exception:
        return None, None


def _zero_gaps_ms(payload, rate, min_gap_sec=0.3):
    """内部静音段（连续零样本）时长列表；排除首尾补零。"""
    if not payload or rate <= 0:
        return []
    frames = len(payload) // 2
    if frames <= 0:
        return []
    # 找到首/尾非零帧，尾部补齐静音不计入内部停顿
    first, last = None, None
    for idx in range(frames):
        if payload[idx * 2:idx * 2 + 2] != b'\x00\x00':
            if first is None:
                first = idx
            last = idx
    if first is None or last is None:
        return []
    gaps = []
    run = 0
    for idx in range(first, last + 1):
        silent = payload[idx * 2:idx * 2 + 2] == b'\x00\x00'
        if silent:
            run += 1
            continue
        if run >= int(rate * min_gap_sec):
            gaps.append(round(run / rate * 1000, 1))
        run = 0
    if run >= int(rate * min_gap_sec):
        gaps.append(round(run / rate * 1000, 1))
    return gaps


def _plan_overlap_ms(plans, rate):
    """跨轮落位区间重叠量（后轮覆盖前轮的区域），用于提示旧轨叠音风险。"""
    intervals = sorted((start, start + len(chunk)) for plan in plans for start, chunk in plan)
    overlap = 0
    covered_end = -1
    for start, end in intervals:
        if start < covered_end:
            overlap += min(end, covered_end) - start
        covered_end = max(covered_end, end)
    return round(overlap / 2 / rate * 1000, 1) if rate else 0


def _load_timeline(session, task_id, case_id):
    """取该用例最新一条带 timeline 的结果（含 id / created_at / timeline）。"""
    from sqlalchemy import text
    rows = session.execute(text(
        """
        SELECT id, created_at, algorithm_result
        FROM test_results
        WHERE task_id = :task_id AND test_case_id = :case_id AND deleted = false
        ORDER BY id DESC LIMIT 10
        """
    ), {'task_id': task_id, 'case_id': case_id}).fetchall()
    for result_id, created_at, algo_result in rows:
        payload = _json_obj(algo_result) or {}
        timeline = payload.get('timeline')
        if isinstance(timeline, dict) and timeline.get('t0_epoch') is not None:
            return result_id, created_at, timeline
    return None, None, None


def _wav_bytes(payload, rate):
    """PCM → WAV bytes（s16 单声道），供 OSS 上传使用。"""
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(int(rate))
        writer.writeframes(payload)
    return buf.getvalue()


def _write_wav(path, payload, rate):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fp:
        fp.write(_wav_bytes(payload, rate))


def _split_storage_path(path):
    """oss://case_result/{key} → (category, key)。"""
    scheme, _, rest = str(path).partition('://')
    category, _, key = rest.partition('/')
    return scheme, category, key


def _apply_rebuild(storage, report, new_payload, out_rate, old_path, old_raw):
    """备份旧对象后同名覆盖；任一步失败不写原 key。"""
    if not old_path or not old_raw:
        report['apply_skipped_reason'] = '缺少旧 AI 轨对象，无法备份/覆盖'
        return
    scheme, category, key = _split_storage_path(old_path)
    if scheme != 'oss' or not category or not key:
        report['apply_skipped_reason'] = f'不支持的对象路径: {old_path}'
        return
    if not report.get('bytes_ok') or report.get('length_ok') is False:
        report['apply_skipped_reason'] = '校验未通过（bytes_ok/length_ok）'
        return
    backup_key = (key[:-4] + '.orig.wav') if key.lower().endswith('.wav') \
        else key + '.orig'
    backup_path = f'oss://{category}/{backup_key}'
    try:
        if storage.exists(backup_path):
            report['backup_existing'] = True
        else:
            storage.save_bytes(old_raw, category, backup_key,
                               content_type='audio/wav')
        storage.save_bytes(_wav_bytes(new_payload, out_rate), category, key,
                           content_type='audio/wav')
        report['applied'] = True
        report['uploaded_path'] = old_path
        report['backup_path'] = backup_path
    except Exception as exc:
        report['apply_skipped_reason'] = f'上传失败: {exc}'


def _rebuild_case(planner, session, storage, task_id, case_id, write_wav, out_dir,
                  only_affected=False, apply=False, apply_all=False):
    """单用例重建 + 校验（apply 时备份旧对象后同名覆盖），返回报告 dict。"""
    started = time.time()
    detail_path = _detail_path(task_id, case_id)
    report = {
        'task_id': task_id,
        'test_case_id': case_id,
        'detail_path': detail_path,
        'detail_exists': os.path.exists(detail_path),
        'status': 'OK',
        'notes': [],
    }
    if not report['detail_exists']:
        report.update(status='SKIP', notes=['rounds_detail.json 不存在'])
        return report, None

    detail_mtime = datetime.fromtimestamp(os.path.getmtime(detail_path), timezone.utc)
    report['detail_mtime'] = detail_mtime.isoformat()
    try:
        with open(detail_path, 'r', encoding='utf-8') as fp:
            detail = json.load(fp)
    except Exception as exc:
        report.update(status='ERROR', notes=[f'读取明细失败: {exc}'])
        return report, None

    result_id, created_at, timeline = _load_timeline(session, task_id, case_id)
    report['result_id'] = result_id
    report['result_created_at'] = created_at.isoformat() if created_at else None
    if not timeline:
        report.update(status='SKIP', notes=['未找到带 timeline 的测试结果'])
        return report, None
    if created_at:
        # DB 时间为 naive UTC，与文件 mtime（UTC aware）对齐后再比较
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        shift_min = (detail_mtime - created_at).total_seconds() / 60.0
        report['detail_time_shift_min'] = round(shift_min, 1)
        if abs(shift_min) > 30:
            report['notes'].append(
                '明细与结果时间相差 >30min：明细可能已被新执行覆盖，勿回写')

    t0 = float(timeline['t0_epoch'])
    out_rate = int(timeline.get('ai_output_rate') or 0)
    in_rate = int(timeline.get('user_input_rate') or 0)
    report.update(t0_epoch=t0, ai_output_rate=out_rate, user_input_rate=in_rate)
    if out_rate <= 0:
        report.update(status='ERROR', notes=['timeline.ai_output_rate 缺失'])
        return report, None

    # 用户轨时长（与线上 target_sec 口径一致；缺失时用输入窗口兜底）
    user_payload = b''
    user_sec = 0.0
    if timeline.get('user_input_wav'):
        try:
            raw = storage.load_bytes(timeline['user_input_wav'])
            params, user_payload = _wav_payload(raw)
            if params:
                user_sec = params['frames'] / float(params['rate'])
                report['user_wav_duration_sec'] = round(user_sec, 3)
        except Exception as exc:
            report['notes'].append(f'用户轨读取失败: {exc}')
    if not user_sec:
        end_ms = max((r.get('input_end_ms') or 0)
                     for r in (timeline.get('rounds') or []) if isinstance(r, dict)) if timeline.get('rounds') else 0
        if end_ms and in_rate > 0:
            user_sec = end_ms / 1000.0
            report['notes'].append('用户轨音频缺失，用 input_end_ms 估算时长')

    # 逐轮重建（与线上 _save_timeline_audios 完全同序：逐轮 plan 后写入会话缓冲）
    plans = []
    chunk_bytes = 0
    chunk_count = 0
    for round_obj in detail.get('rounds') or []:
        chunks = _round_chunks(round_obj)
        if not chunks:
            continue
        pcm = b''.join(item[1] for item in chunks)
        marks = [(item[0], len(item[1])) for item in chunks]
        plan, _placed_end = planner(pcm, marks, out_rate, t0)
        plans.append(plan)
        chunk_bytes += len(pcm)
        chunk_count += len(chunks)
        report['rounds_with_audio'] = report.get('rounds_with_audio', 0) + 1

    placed_end = max((start + len(chunk) for plan in plans for start, chunk in plan), default=0)
    target_sec = max(user_sec, placed_end / 2.0 / out_rate)
    target_frames = int(round(target_sec * out_rate))
    buffer = bytearray(target_frames * 2)
    for plan in plans:
        for start, chunk in plan:
            buffer[start:start + len(chunk)] = chunk

    new_payload = bytes(buffer)
    new_sec = target_frames / float(out_rate)
    report.update(
        chunk_count=chunk_count,
        chunk_bytes=chunk_bytes,
        planned_bytes=sum(len(chunk) for plan in plans for _, chunk in plan),
        placed_end_ms=round(placed_end / 2.0 / out_rate * 1000, 1),
        new_ai_duration_sec=round(new_sec, 3),
        plan_overlap_ms=_plan_overlap_ms(plans, out_rate),
        internal_zero_gaps_ms=_zero_gaps_ms(new_payload, out_rate),
    )
    # 音频不丢：原始解码字节必须全部进入 plan
    report['bytes_ok'] = report['chunk_bytes'] == report['planned_bytes']
    # 时长校验：AI 轨与用户轨等长（±1 帧）
    if user_sec:
        report['length_ok'] = abs(new_sec - user_sec) <= (1.0 / out_rate)
    else:
        report['length_ok'] = None

    # 与旧 AI 轨对比（OSS 读取失败不阻塞报告）
    old_payload = b''
    old_raw = b''
    old_sec = None
    old_path = timeline.get('ai_output_wav')
    if old_path:
        try:
            old_raw = storage.load_bytes(old_path)
            params, old_payload = _wav_payload(old_raw)
            if params:
                old_sec = params['frames'] / float(params['rate'])
                report['old_ai_duration_sec'] = round(old_sec, 3)
                report['old_ai_rate'] = params['rate']
                report['old_ai_path'] = old_path
                max_len = max(len(old_payload), len(new_payload))
                length_delta_ms = round((len(old_payload) - len(new_payload))
                                        / 2.0 / out_rate * 1000, 1)
                report['length_delta_ms'] = length_delta_ms
                same_format = (params['rate'] == out_rate and params['channels'] == 1
                               and params['sampwidth'] == 2)
                if same_format and abs(length_delta_ms) <= 50:
                    # 长度差在 50ms 内视为同一目标长度（不同采样率取整差异），
                    # 短轨补零后逐字节比较。
                    old_cmp = old_payload.ljust(max_len, b'\x00')
                    new_cmp = new_payload.ljust(max_len, b'\x00')
                    report['byte_identical'] = old_cmp == new_cmp
                    if not report['byte_identical']:
                        diff = sum(1 for a, b in zip(old_cmp, new_cmp) if a != b)
                        report['diff_ratio'] = round(diff / max_len, 4)
                elif not same_format:
                    report['byte_identical'] = False
                    report['notes'].append('旧轨采样率/声道/位宽与重建轨不一致，未做字节对比')
                else:
                    report['byte_identical'] = False
                    report['notes'].append(
                        f'旧轨与重建轨长度相差 {length_delta_ms:.1f}ms（>50ms），未做字节对比')
        except Exception as exc:
            report['notes'].append(f'旧 AI 轨读取失败: {exc}')

    # 是否“有影响”：字节不同或内部停顿数不同
    changed = report.get('byte_identical') is False
    report['affected'] = bool(changed)
    if changed and old_sec is not None:
        report['notes'].append('重建轨与旧轨不同（预期：停顿被保留）')
    if report.get('status') == 'OK' and (report.get('bytes_ok') is False
                                         or report.get('length_ok') is False):
        report['status'] = 'WARN'
    if not report.get('bytes_ok'):
        report['notes'].append('原始解码字节与落位字节不一致')

    if write_wav and (report['affected'] or not only_affected):
        wav_path = os.path.join(out_dir, str(task_id), str(case_id),
                                'timeline_ai_rebuilt.wav')
        _write_wav(wav_path, new_payload, out_rate)
        report['rebuilt_wav'] = wav_path

    # apply：默认只覆盖“确有差异”的用例，避免无意义改写历史对象
    if apply and (report['affected'] or apply_all):
        _apply_rebuild(storage, report, new_payload, out_rate, old_path, old_raw)
    elif apply:
        report['apply_skipped_reason'] = '重建轨与旧轨一致，跳过覆盖'

    report['elapsed_ms'] = round((time.time() - started) * 1000, 1)
    return report, detail_mtime


def _iter_cases(task_id, case_ids=None, limit=None):
    base = os.path.join(_storage_root(), 'case_result', str(task_id))
    if not os.path.isdir(base):
        return []
    cases = sorted(os.listdir(base))
    if case_ids:
        wanted = {str(item) for item in case_ids}
        cases = [c for c in cases if c in wanted]
    if limit:
        cases = cases[:limit]
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Realtime 时间轴离线重建（默认 dry-run 只读；'
                    '--apply 时备份旧对象后同名覆盖并可直接重新评估）')
    parser.add_argument('--task-ids', required=True,
                        help='任务 ID，逗号分隔，例如 547,541')
    parser.add_argument('--case-ids', default='',
                        help='只处理指定用例 ID，逗号分隔')
    parser.add_argument('--limit', type=int, default=0,
                        help='每个任务最多处理多少条用例（0=不限）')
    parser.add_argument('--write-wav', action='store_true',
                        help='写出重建 wav（默认只输出报告）')
    parser.add_argument('--only-affected', action='store_true',
                        help='只保留与旧轨有差异的用例')
    parser.add_argument('--apply', action='store_true',
                        help='备份旧对象后同名覆盖到 OSS（仅处理有差异用例）')
    parser.add_argument('--apply-all', action='store_true',
                        help='与 --apply 连用：无差异用例也覆盖（默认不覆盖）')
    parser.add_argument('--out-dir', default='',
                        help='报告/输出目录（默认 storage 下 timeline_dry_run/<时间戳>）')
    parser.add_argument('--jsonl', default='report.jsonl', help='报告文件名（jsonl）')
    parser.add_argument('--csv', default='report.csv', help='汇总文件名（csv）')
    args = parser.parse_args(argv)

    task_ids = [item.strip() for item in args.task_ids.split(',') if item.strip()]
    case_ids = [item.strip() for item in args.case_ids.split(',') if item.strip()]
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    out_dir = args.out_dir or os.path.join(_storage_root(), 'timeline_dry_run', stamp)
    os.makedirs(out_dir, exist_ok=True)

    from shared.infrastructure.storage import storage
    planner = _load_planner()
    session = _load_db_session()
    reports = []
    try:
        for task_id in task_ids:
            cases = _iter_cases(task_id, case_ids=case_ids or None,
                                limit=args.limit or None)
            print(f'[task {task_id}] 待处理用例: {len(cases)}')
            for idx, case_id in enumerate(cases, 1):
                try:
                    report, _ = _rebuild_case(
                        planner, session, storage, task_id, case_id,
                        write_wav=args.write_wav, out_dir=out_dir,
                        only_affected=args.only_affected,
                        apply=args.apply or args.apply_all,
                        apply_all=args.apply_all)
                except Exception as exc:
                    report = {'task_id': task_id, 'test_case_id': case_id,
                              'status': 'ERROR', 'notes': [f'未预期异常: {exc}']}
                changed = bool(report.get('affected'))
                if args.only_affected and not changed:
                    continue
                reports.append(report)
                if idx % 20 == 0:
                    print(f'  ... {idx}/{len(cases)}')
    finally:
        try:
            session.close()
        except Exception:
            pass

    jsonl_path = os.path.join(out_dir, args.jsonl)
    with open(jsonl_path, 'w', encoding='utf-8') as fp:
        for report in reports:
            fp.write(json.dumps(report, ensure_ascii=False) + '\n')

    csv_path = os.path.join(out_dir, args.csv)
    fields = ['task_id', 'test_case_id', 'result_id', 'status', 'affected',
              'byte_identical', 'diff_ratio', 'chunk_count', 'chunk_bytes',
              'bytes_ok', 'length_ok', 'old_ai_duration_sec',
              'new_ai_duration_sec', 'user_wav_duration_sec',
              'placed_end_ms', 'plan_overlap_ms', 'internal_zero_gaps_ms',
              'length_delta_ms', 'applied', 'uploaded_path', 'backup_path',
              'backup_existing', 'apply_skipped_reason',
              'detail_time_shift_min', 'rebuilt_wav', 'notes']
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as fp:
        writer = csv.DictWriter(fp, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for report in reports:
            row = dict(report)
            row['internal_zero_gaps_ms'] = json.dumps(
                row.get('internal_zero_gaps_ms') or [], ensure_ascii=False)
            row['notes'] = ' | '.join(row.get('notes') or [])
            writer.writerow(row)

    total = len(reports)
    ok = sum(1 for r in reports if r.get('status') == 'OK')
    warn = sum(1 for r in reports if r.get('status') == 'WARN')
    skip = sum(1 for r in reports if r.get('status') == 'SKIP')
    err = sum(1 for r in reports if r.get('status') == 'ERROR')
    affected = sum(1 for r in reports if r.get('affected'))
    applied = sum(1 for r in reports if r.get('applied'))
    print(f'完成: {total} 条  OK={ok} WARN={warn} SKIP={skip} ERROR={err} '
          f'affected={affected} applied={applied}')
    print(f'报告: {jsonl_path}')
    print(f'汇总: {csv_path}')
    if args.write_wav:
        print(f'wav : {out_dir}')
    return 0 if err == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
