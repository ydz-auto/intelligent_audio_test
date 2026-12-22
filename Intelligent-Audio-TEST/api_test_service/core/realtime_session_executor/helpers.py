# -*- coding: utf-8 -*-
"""实时会话执行的纯函数辅助（从 realtime_session_executor.py 拆出，行为不变）。"""
from __future__ import annotations

from shared.utils.timeline_text import split_text_by_durations


def _render_placeholders(value, context):
    """把模板中的 ``{{key}}`` 替换为 context 里的值（支持嵌套 dict / list）。"""
    if isinstance(value, dict):
        return {k: _render_placeholders(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_placeholders(v, context) for v in value]
    if isinstance(value, str):
        for key, item in (context or {}).items():
            value = value.replace('{{' + str(key) + '}}', str(item))
    return value


def _is_quota_exceeded(detail) -> bool:
    """厂商实时会话并发配额错误判定（火山 45000292 / 通用 quota、concurrency 文案）。

    仅配额类错误允许退避重试；鉴权、协议错误重试无意义，立即失败。
    """
    text = str(detail or '').lower()
    return any(k in text for k in ('45000292', 'quota', 'concurrency'))


def _plan_paced_chunks(pcm: bytes, marks, rate: int, t0: float):
    """AI 轨逐 chunk 落位计划：[(起始字节, chunk), ...] + 实际落位末尾字节。

    入参 marks 为「(到达时间戳, 字节数)」列表（client.ai_audio_marks），pcm 为
    同一轮 AI 回传音频的连续拼接。落位规则：

    - 同一 burst 内（到达时刻早于上一块末尾）→ 紧接上一块，不重叠、不丢音频；
    - burst 之间（到达时刻晚于上一块末尾）→ 按到达时刻落位，保留真实停顿；
    - marks 与 pcm 长度不齐时，剩余尾巴紧接最后一块（不丢音频）。

    旧实现从首帧起连续铺满，把「模型停下再开口」的停顿压掉，评估侧看不到
    m_next 恢复段，打断时延全部无值（任务 541 一次打断用例根因）。
    """
    plan = []
    cursor = 0
    offset = 0
    for ts, size in marks:
        size = int(size or 0)
        if size <= 0:
            continue
        chunk = pcm[offset:offset + size]
        if not chunk:
            break
        start = max(cursor, max(0, int(round((ts - t0) * rate))) * 2)
        plan.append((start, chunk))
        cursor = start + len(chunk)
        offset += size
    if offset < len(pcm) and plan:
        # 末块之后仍有字节（到达标记缺失/截断）→ 紧接，保证音频不丢
        plan.append((cursor, pcm[offset:]))
        cursor += len(pcm) - offset
    return plan, cursor


AI_BURST_GAP_SPLIT_MS = 200


def _ai_burst_ranges(plan, out_rate: int) -> list:
    """AI 落位计划 → 语音片段毫秒区间 ``[[start_ms, end_ms], ...]``（去停顿）。

    ``_plan_paced_chunks`` 在 burst 内紧接（start == 上一块末尾），burst 之间按
    到达时刻留出真实停顿；这里把停顿（≥ AI_BURST_GAP_SPLIT_MS）切成独立片段，
    供 STM/RTTM 按真实说话段输出，而不是把整轮压成一条连续色条。
    """
    if not plan or out_rate <= 0:
        return []

    def _ms(byte_offset: int) -> int:
        return round(byte_offset / 2 / out_rate * 1000)

    bursts = []
    cur_start = None
    cur_end = None
    for start, chunk in plan:
        end = start + len(chunk)
        if cur_start is None:
            cur_start, cur_end = start, end
            continue
        gap_ms = (start - cur_end) / 2 / out_rate * 1000
        if gap_ms >= AI_BURST_GAP_SPLIT_MS:
            bursts.append([_ms(cur_start), _ms(cur_end)])
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    if cur_start is not None and cur_end is not None:
        bursts.append([_ms(cur_start), _ms(cur_end)])
    return bursts


def timeline_segments(timeline) -> list:
    """会话时间轴 → 说话人段（user/ai 双轨，单位秒）。

    rounds 内毫秒字段均相对会话 t0：user 段取 input_start→input_end；
    AI 段优先取 ``ai_segments_ms``（按真实停顿切分的语音片段），旧数据
    无该字段时回退 ``ai_start_ms``→``ai_end_ms`` 整轮一条。
    user 段文本取该轮 ``question_text``（用户输入文本），AI 段文本取
    该轮 ``reply_text``（结果回复文本），供 STM/RTTM 文本列与报告时间轴
    hover 展示；换行折叠为单空格，避免破坏 STM 行结构。
    """
    segments = []
    for meta in timeline.get('rounds') or []:
        question_text = ' '.join(str(meta.get('question_text') or '').split())
        reply_text = ' '.join(str(meta.get('reply_text') or '').split())
        reply_texts = [
            ' '.join(str(t or '').split())
            for t in (meta.get('reply_texts') or [])
        ]
        if not any(t for t in reply_texts) and reply_text:
            reply_texts = [reply_text]
        reply_audio_ms = []
        for item in (meta.get('reply_audio_ms') or []):
            try:
                reply_audio_ms.append(float(item or 0))
            except (TypeError, ValueError):
                reply_audio_ms.append(0.0)
        in_start = meta.get('input_start_ms')
        in_end = meta.get('input_end_ms')
        if in_start is not None and in_end is not None and in_end > in_start:
            segments.append({'speaker': 'user', 'start': in_start / 1000.0,
                             'end': in_end / 1000.0, 'text': question_text})
        ai_bursts = meta.get('ai_segments_ms')
        bursts = []
        if isinstance(ai_bursts, list):
            for burst in ai_bursts:
                if not isinstance(burst, (list, tuple)) or len(burst) < 2:
                    continue
                try:
                    b_start = float(burst[0])
                    b_end = float(burst[1])
                except (TypeError, ValueError):
                    continue
                if b_end > b_start:
                    bursts.append((b_start / 1000.0, b_end / 1000.0))
        if bursts:
            # 同轮多次回复（如顺延回复+打断回复）：按回复音频时长计算每次回复在
            # 时间轴上的起止边界；跨回复边界的 AI 语音片段在边界处拆开，避免把
            # 后续回复文本压到前一段。同一回复被停顿切成多个语音片段时，按片段
            # 时长比例拆分该回复文本，使每个片段只展示该时段对应的文字（不再
            # 每个色块都重复整段全文）。
            if reply_texts:
                intervals = []
                if (len(reply_texts) > 1
                        and len(reply_audio_ms) == len(reply_texts)
                        and sum(reply_audio_ms) > 0
                        and meta.get('ai_start_ms') is not None):
                    cursor = float(meta['ai_start_ms']) / 1000.0
                    for ms, text in zip(reply_audio_ms, reply_texts):
                        dur = max(0.0, ms) / 1000.0
                        intervals.append((cursor, cursor + dur, text))
                        cursor += dur

                def _reply_index_at(t):
                    for i, (_s, _e, _text) in enumerate(intervals):
                        if t < _e:
                            return i
                    return len(intervals) - 1

                # 先切成 (start, end, reply_idx) 片段：跨回复边界的 burst 按边界拆开
                pieces = []
                texts = reply_texts
                if intervals:
                    for b_start, b_end in bursts:
                        idx_start = _reply_index_at(b_start)
                        idx_end = _reply_index_at(max(b_start, b_end - 1e-6))
                        if idx_start == idx_end:
                            pieces.append((b_start, b_end, idx_start))
                            continue
                        cuts = [b_start]
                        for _s, _e, _text in intervals:
                            if b_start < _s < b_end:
                                cuts.append(_s)
                        cuts.append(b_end)
                        cuts = sorted(set(cuts))
                        for s, e in zip(cuts[:-1], cuts[1:]):
                            if e - s <= 1e-6:
                                continue
                            pieces.append((s, e, _reply_index_at((s + e) / 2.0)))
                elif len(reply_texts) == len(bursts):
                    pieces = [(b_start, b_end, i)
                              for i, (b_start, b_end) in enumerate(bursts)]
                elif len(reply_texts) <= 1:
                    pieces = [(b_start, b_end, 0) for b_start, b_end in bursts]
                else:
                    # 片段数与回复数无法一一对应：合并文本后按片段时长比例拆分
                    texts = [' '.join(t for t in reply_texts if t)]
                    pieces = [(b_start, b_end, 0) for b_start, b_end in bursts]

                piece_texts = {}
                for idx in sorted({item[2] for item in pieces}):
                    indexes = [i for i, item in enumerate(pieces) if item[2] == idx]
                    durations = [pieces[i][1] - pieces[i][0] for i in indexes]
                    parts = split_text_by_durations(texts[idx], durations)
                    for i, part in zip(indexes, parts):
                        piece_texts[i] = part
                for i, (s, e, _idx) in enumerate(pieces):
                    segments.append({'speaker': 'ai', 'start': s, 'end': e,
                                     'text': piece_texts.get(i, '')})
            else:
                for b_start, b_end in bursts:
                    segments.append({'speaker': 'ai', 'start': b_start,
                                     'end': b_end, 'text': ''})
            continue
        ai_start = meta.get('ai_start_ms')
        ai_end = meta.get('ai_end_ms')
        if ai_start is not None and ai_end is not None and ai_end > ai_start:
            segments.append({'speaker': 'ai', 'start': ai_start / 1000.0,
                             'end': ai_end / 1000.0,
                             'text': ' '.join(t for t in reply_texts if t)})
    return segments
