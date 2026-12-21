"""说话人时间轴文本生成（VOICE_LLM 双轨等算法共用）。

统一 STM / RTTM 文本口径，前端时间轴对比直接解析：
- STM:  ``<file> <chnl> <speaker> <start_s> <end_s> <text>``
- RTTM: ``SPEAKER <file> <chnl> <start_s> <dur_s> <NA> <NA> <speaker> <conf> <text>``
入参段为 dict：``{speaker, start, end, text}``，时间单位秒（相对时间轴 0 点）。
"""

from typing import Dict, Iterable, List

#: 回复文本按语音片段拆分时每段至少保留的字符数（过短文本不拆，避免出现单字片段）
MIN_SPLIT_PART_CHARS = 3

_SPLIT_PUNCT = set('。！？；，、.!?;,：: \t\n')


def split_text_by_durations(text: str, durations: Iterable[float],
                            min_part_chars: int = MIN_SPLIT_PART_CHARS) -> List[str]:
    """按各语音片段时长比例拆分一条回复文本。

    同一回复被停顿切成多个 AI 片段时，每个片段只携带该时段对应的文字，
    避免所有色块悬浮都展示同一段全文；切分点优先落在标点/空白之后，
    且不拆开 ``**加粗**`` 成对标记。文本过短（不足每段最小字符数）时
    保持整段文本，避免拆出单字片段。
    """
    raw = str(text or '').strip()
    durs = [max(0.0, float(d or 0)) for d in durations or []]
    count = len(durs)
    if count <= 0:
        return []
    if count == 1 or not raw:
        return [raw] + [''] * (count - 1)
    total = sum(durs)
    length = len(raw)
    min_chars = max(1, int(min_part_chars))
    if total <= 0 or length < min_chars * count:
        return [raw] * count

    # 候选切分点：标点/空白之后，且不在 ** 加粗标记内部
    candidates = [0, length]
    bold = 0
    idx = 0
    while idx < length:
        if raw.startswith('**', idx):
            bold += 1
            idx += 2
            continue
        if idx + 1 < length and raw[idx] in _SPLIT_PUNCT and bold % 2 == 0:
            candidates.append(idx + 1)
        idx += 1
    candidates = sorted(set(candidates))

    cuts = [0]
    cum = 0.0
    for i in range(count - 1):
        cum += durs[i]
        target = length * cum / total
        lo = cuts[-1] + min_chars
        hi = length - min_chars * (count - 1 - i)
        valid = [pos for pos in candidates if lo <= pos <= hi]
        if valid:
            best = min(valid, key=lambda pos: abs(pos - target))
        else:
            best = max(lo, min(hi, int(round(target))))
        if best <= cuts[-1]:
            best = cuts[-1] + 1
        cuts.append(best)
    cuts.append(length)
    return [raw[a:b].strip() for a, b in zip(cuts[:-1], cuts[1:])]


def _clean_segments(segments: Iterable[Dict]) -> List[Dict]:
    """过滤非法段（缺说话人 / 非数值 / 零宽）并按开始时间排序。"""
    cleaned: List[Dict] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        try:
            speaker = str(seg.get('speaker') or '').strip()
            start = float(seg.get('start'))
            end = float(seg.get('end'))
        except (TypeError, ValueError):
            continue
        if not speaker or end <= start:
            continue
        cleaned.append({
            'speaker': speaker,
            'start': max(0.0, start),
            'end': end,
            'text': str(seg.get('text') or '').strip(),
        })
    return sorted(cleaned, key=lambda item: item['start'])


def segments_to_stm(segments: Iterable[Dict], file_name: str = 'session',
                    channel: str = '1') -> str:
    """段列表 → STM 文本（无有效段返回空串）。"""
    lines = []
    for seg in _clean_segments(segments):
        line = (f"{file_name} {channel} {seg['speaker']} "
                f"{seg['start']:.3f} {seg['end']:.3f} {seg['text']}")
        lines.append(line.rstrip())
    return '\n'.join(lines)


def segments_to_rttm(segments: Iterable[Dict], file_name: str = 'session',
                     channel: str = '1') -> str:
    """段列表 → RTTM 文本（无有效段返回空串）。"""
    lines = []
    for seg in _clean_segments(segments):
        line = (f"SPEAKER {file_name} {channel} {seg['start']:.3f} "
                f"{seg['end'] - seg['start']:.3f} <NA> <NA> {seg['speaker']} <NA> {seg['text']}")
        lines.append(line.rstrip())
    return '\n'.join(lines)


def build_timeline_text(segments: Iterable[Dict], file_name: str = 'session'
                        ) -> Dict[str, str]:
    """段列表 → ``{stm_hyp, rttm_hyp}``（写入算法结果供前端时间轴解析）。"""
    return {
        'stm_hyp': segments_to_stm(segments, file_name=file_name),
        'rttm_hyp': segments_to_rttm(segments, file_name=file_name),
    }
