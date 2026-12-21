# -*- coding: utf-8 -*-
"""评估 ASR 文本回填时间轴 STM/RTTM（统一能力）。

背景：E2E 设备侧不一定能抓到应用界面文本；评估侧（turn_eval / 话轮评估等）
已对双轨/整段录音做过 ASR，响应里带：
  - ``full_timeline_input.full_word_timeline``：词级 ASR（speaker=user/model + start/end/text）
  - ``interaction_text``：``query [m:ss; m:ss]文本`` / ``answer [m:ss; m:ss]文本`` 文本时间线

本模块把评估 ASR 文本按时间回填到结果的时间轴文本列（STM/RTTM）：
  - 只填空文本段，不覆盖 API 事件文本 / 设备 UI 抓取文本（优先级更高）；
  - 支持 E2E 逐轮结果（``rounds[*].output.stm_hyp``，按 ``start_ms`` 轮次偏移对齐）；
  - 支持 API realtime 结果（顶层 ``stm_hyp``，ASR 时间轴即会话时间轴）。

纯函数逻辑，不依赖 DB/服务；由 evaluation_service 评估完成写快照时调用，
也可由历史回填脚本复用。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from shared.utils.timeline_text import segments_to_rttm, segments_to_stm

_STM_LINE_RE = re.compile(r'^\s*(\S+)\s+(\S+)\s+(\S+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)(?:\s+(.*))?$')
_INTERACTION_LINE_RE = re.compile(
    r'^(query|answer|user|ai|model)\s*\[(\d+):(\d+(?:\.\d+)?)\s*;\s*(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$',
    re.IGNORECASE,
)


def _to_float(value) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if num == num and abs(num) != float('inf') else None


def _normalize_speaker(speaker: Any) -> str:
    text = str(speaker or '').strip().lower()
    if text in ('user', 'query', 'human', '用户'):
        return 'user'
    if text in ('model', 'ai', 'assistant', 'answer', 'bot', '模型'):
        return 'ai'
    return text


def _unwrap_payload(payload: Any) -> dict:
    """剥离 {code,data:{result:{...}}} 包装，返回 calc result dict。"""
    current = payload
    if isinstance(current, str):
        try:
            current = json.loads(current)
        except (TypeError, ValueError):
            return {}
    for _ in range(3):
        if not isinstance(current, dict):
            return {}
        if 'code' in current and 'data' in current:
            current = current.get('data')
            continue
        if 'result' in current and isinstance(current.get('result'), dict):
            current = current.get('result')
            continue
        break
    return current if isinstance(current, dict) else {}


def _extract_words_from_response(payload: dict) -> List[dict]:
    """从单份评估响应里提取词级 ASR 时间线。"""
    full_input = payload.get('full_timeline_input')
    if not isinstance(full_input, dict):
        return []
    raw_words = full_input.get('full_word_timeline')
    if not isinstance(raw_words, list):
        return []
    words = []
    for word in raw_words:
        if not isinstance(word, dict):
            continue
        speaker = _normalize_speaker(word.get('speaker'))
        start = _to_float(word.get('start'))
        end = _to_float(word.get('end'))
        text = str(word.get('text') or '')
        if not speaker or start is None or end is None or end < start:
            continue
        words.append({
            'speaker': speaker,
            'start': start,
            'end': end,
            'text': text,
            'is_word': True,
        })
    return words


def _extract_interaction_segments(payload: dict) -> List[dict]:
    """interaction_text 文本时间线兜底解析（无词级时间线时使用）。"""
    text = payload.get('interaction_text')
    if not isinstance(text, str) or not text.strip():
        return []
    segments = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _INTERACTION_LINE_RE.match(line)
        if not match:
            continue
        label, m1, s1, m2, s2, body = match.groups()
        speaker = _normalize_speaker(label)
        start = int(m1) * 60 + float(s1)
        end = int(m2) * 60 + float(s2)
        if end < start:
            continue
        segments.append({
            'speaker': speaker,
            'start': start,
            'end': end,
            'text': str(body or '').strip(),
            'is_word': False,
        })
    return segments


def extract_asr_entries(dim_result_rows: List[dict]) -> List[dict]:
    """从维度评估结果行（含 raw payload）提取 ASR 文本时间线。

    优先词级 ``full_word_timeline``（多个维度重复时取最完整的一份）；
    没有词级时回退解析 ``interaction_text``。
    """
    best_words: List[dict] = []
    fallback_segments: List[dict] = []
    for row in dim_result_rows or []:
        if not isinstance(row, dict):
            continue
        payload = _unwrap_payload(row.get('api_raw_response'))
        if not payload:
            continue
        words = _extract_words_from_response(payload)
        if len(words) > len(best_words):
            best_words = words
        segs = _extract_interaction_segments(payload)
        if len(segs) > len(fallback_segments):
            fallback_segments = segs
    entries = best_words or fallback_segments
    entries.sort(key=lambda item: (item['start'], item['end']))
    return entries


def _parse_stm(stm_text: str) -> Tuple[List[dict], str, str]:
    segments = []
    file_name = 'session'
    channel = '1'
    for raw_line in str(stm_text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _STM_LINE_RE.match(line)
        if not match:
            continue
        file_name, channel, speaker, start_s, end_s, text = match.groups()
        start = _to_float(start_s)
        end = _to_float(end_s)
        if start is None or end is None or end <= start:
            continue
        segments.append({
            'speaker': speaker,
            'start': start,
            'end': end,
            'text': str(text or '').strip(),
        })
    return segments, file_name, channel


def _join_texts(entries: List[dict]) -> str:
    texts = [str(e.get('text') or '') for e in entries if str(e.get('text') or '')]
    if not texts:
        return ''
    if all(e.get('is_word') for e in entries):
        return ''.join(texts)
    return ' '.join(texts)


def fill_stm_text_with_asr(stm_text: str, asr_entries: List[dict],
                           offset_sec: float = 0.0) -> Optional[dict]:
    """把 ASR 文本填入 STM 空文本段，返回新的 ``{stm_hyp, rttm_hyp}``；无变化返回 None。

    ``offset_sec``：该 STM 的 0 点相对 ASR 时间轴起点的偏移（E2E 按轮次 start_ms 计算）。
    已有非空文本的段保持不变（API 事件 / UI 抓取文本优先）。
    """
    if not stm_text or not asr_entries:
        return None
    segments, file_name, channel = _parse_stm(stm_text)
    if not segments:
        return None
    changed = False
    for seg in segments:
        if seg.get('text'):
            continue
        speaker = _normalize_speaker(seg['speaker'])
        lo = seg['start'] + offset_sec
        hi = seg['end'] + offset_sec
        matched = []
        for entry in asr_entries:
            if entry['speaker'] != speaker:
                continue
            # 词/段与目标段有时间交集即归属；词级按起点落在段区间内优先
            if entry['end'] > lo and entry['start'] < hi:
                matched.append(entry)
        if not matched:
            continue
        text = _join_texts(matched)
        if text:
            seg['text'] = text
            changed = True
    if not changed:
        return None
    return {
        'stm_hyp': segments_to_stm(segments, file_name=file_name, channel=channel),
        'rttm_hyp': segments_to_rttm(segments, file_name=file_name, channel=channel),
    }


def _texts_from_stm(stm_text: str) -> Dict[str, str]:
    """从 STM 段汇总 user / ai 文本（用于回填 question/answer）。"""
    segments, _, _ = _parse_stm(stm_text)
    user_parts, ai_parts = [], []
    for seg in segments:
        if not seg.get('text'):
            continue
        if _normalize_speaker(seg['speaker']) == 'user':
            user_parts.append(seg['text'])
        else:
            ai_parts.append(seg['text'])
    return {'user': ' '.join(user_parts).strip(), 'ai': ' '.join(ai_parts).strip()}


def _update_round_algorithm_results(result_data: dict, round_outputs: Dict[int, dict]) -> bool:
    """同步更新 result_data['algorithm_results'] 里逐轮 STM/RTTM/问答文本。"""
    changed = False
    items = result_data.get('algorithm_results')
    if not isinstance(items, list):
        return False
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get('param_code') or '')
        match = re.match(r'^(stm_hyp|rttm_hyp|question|answer)@round:(\d+)$', code)
        if not match:
            continue
        key, round_s = match.groups()
        rn = int(round_s)
        output = round_outputs.get(rn)
        if not output:
            continue
        new_val = output.get(key)
        if new_val is not None and item.get('value') != new_val:
            item['value'] = new_val
            changed = True
    return changed


def backfill_result_payloads(result_data: Optional[dict], algo_result: Optional[dict],
                             dim_result_rows: List[dict]) -> bool:
    """统一回填入口：修改 ``result_data`` 与 ``algo_result`` 中的时间轴文本。

    Returns:
        是否有字段被修改（用于决定是否写回 DB）。
    """
    entries = extract_asr_entries(dim_result_rows)
    if not entries:
        return False
    changed = False

    # ── 1) E2E / 设备结果：algo_result['rounds'][*].output 逐轮 STM ──
    if isinstance(algo_result, dict):
        rounds = algo_result.get('rounds')
        if isinstance(rounds, list):
            outputs = []
            for row in rounds:
                if isinstance(row, dict) and isinstance(row.get('output'), dict):
                    outputs.append(row['output'])
            starts = [_to_float(o.get('start_ms')) for o in outputs]
            starts = [s for s in starts if s is not None]
            base_ms = min(starts) if starts else None
            round_outputs: Dict[int, dict] = {}
            for idx, output in enumerate(outputs):
                rn = int(output.get('round_number') or output.get('round') or idx + 1)
                stm_value = output.get('stm_hyp')
                if not isinstance(stm_value, str) or not stm_value:
                    continue
                start_ms = _to_float(output.get('start_ms'))
                if start_ms is not None and base_ms is not None:
                    offset = (start_ms - base_ms) / 1000.0
                elif len(outputs) == 1:
                    offset = 0.0
                else:
                    offset = 0.0
                filled = fill_stm_text_with_asr(stm_value, entries, offset_sec=offset)
                if filled:
                    output['stm_hyp'] = filled['stm_hyp']
                    output['rttm_hyp'] = filled['rttm_hyp']
                    changed = True
                # 同步补空白的 question / answer 文本字段
                texts = _texts_from_stm(output.get('stm_hyp') or '')
                if texts['user'] and not str(output.get('question') or '').strip():
                    output['question'] = texts['user']
                    changed = True
                if texts['ai'] and not str(output.get('answer') or '').strip():
                    output['answer'] = texts['ai']
                    changed = True
                round_outputs[rn] = output
            if isinstance(result_data, dict) and round_outputs:
                if _update_round_algorithm_results(result_data, round_outputs):
                    changed = True

        # ── 2) API realtime 顶层 STM（结果直接挂在 algo_result 顶层） ──
        top_stm = algo_result.get('stm_hyp')
        if isinstance(top_stm, str) and top_stm:
            filled = fill_stm_text_with_asr(top_stm, entries, offset_sec=0.0)
            if filled:
                algo_result['stm_hyp'] = filled['stm_hyp']
                if 'rttm_hyp' in algo_result:
                    algo_result['rttm_hyp'] = filled['rttm_hyp']
                changed = True

    # ── 3) result_data['algorithm_results'] 顶层/逐轮项兜底同步 ──
    if isinstance(result_data, dict):
        items = result_data.get('algorithm_results')
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = str(item.get('param_code') or '')
                if code not in ('stm_hyp', 'rttm_hyp'):
                    continue
                value = item.get('value')
                if not isinstance(value, str) or not value:
                    continue
                # 优先使用 algo_result 同名字段的最新值（两处口径一致）
                updated = None
                if isinstance(algo_result, dict):
                    updated = algo_result.get(code)
                if updated and updated != value:
                    item['value'] = updated
                    changed = True
                    continue
                filled = fill_stm_text_with_asr(value, entries, offset_sec=0.0)
                if filled:
                    item['value'] = filled[code]
                    changed = True

    return changed


def backfill_history_payload(result_data: Optional[dict], algo_result: Optional[dict],
                             dim_result_rows: List[dict]) -> Tuple[bool, Optional[dict], Optional[dict]]:
    """历史回填辅助：返回 (changed, result_data, algo_result)（就地修改）。"""
    changed = backfill_result_payloads(result_data, algo_result, dim_result_rows)
    return changed, result_data, algo_result
