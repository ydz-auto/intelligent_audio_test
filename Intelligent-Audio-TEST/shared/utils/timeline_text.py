"""说话人时间轴文本生成（VOICE_LLM 双轨等算法共用）。

统一 STM / RTTM 文本口径，前端时间轴对比直接解析：
- STM:  ``<file> <chnl> <speaker> <start_s> <end_s> <text>``
- RTTM: ``SPEAKER <file> <chnl> <start_s> <dur_s> <NA> <NA> <speaker> <conf> <text>``
入参段为 dict：``{speaker, start, end, text}``，时间单位秒（相对时间轴 0 点）。
"""

from typing import Dict, Iterable, List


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
