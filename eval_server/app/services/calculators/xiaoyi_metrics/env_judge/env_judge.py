# -*- coding: utf-8 -*-
"""env_judge.py
环境理解裁判（2026-12 新版）：完整时间线 ASR → 仅取第二轮用户询问/模型回复 → 文本 LLM 对比 correctAnswer。

口径：
  1. 对用户通道与模型通道音频做本地词级 ASR，得到同一时间轴上的词级时间线。
  2. 只取第二轮（用户询问轮）内容：
     - 用户询问词：通过“刚才/刚刚…什么/哪”问句锚点定位，排除第一轮环境音播报/其它内容；
     - 模型回复词：只取问句开始之后的模型词，排除第一轮模型回复。
  3. 将第二轮用户询问 + 模型回复词级时间线送文本 LLM，对比 correctAnswer 判定
     understand_correct 并输出 1-5 语义评分，不再把整段 ai_wav 音频送多模态 LLM。
  4. 音频时延 = 模型回复首词 start_ms − 用户询问末词 end_ms（ASR 词级时间）。
  5. 文本时延 = 模型回复首字 response.audio_transcript.delta 返回时间
                 − 第二轮输入音频最后非静音帧推送完成时间（events 未提供时为空）。

输入:
    user_wav      — 用户通道音频（含环境声 + 用户询问）
    ai_wav        — 模型回复音频（可能含第一轮环境声触发回复）
    played_audios — 保留参数（兼容旧接口；新版时延/判定不再依赖波形对齐）
    correctAnswer — 正确答案（字符串）
    env_type      — false/0=无语义(non_semantic)，true/1=有语义(semantic)
    events        — 可选：接口事件日志列表（含 response.audio_transcript.delta 的 t_ms），用于文本时延
    input_audio_done_ms — 可选：第二轮输入音频完成时间（缺省按用户 wav 最后非静音帧推算）

输出:
    understand_correct / understand_correct_pass / score / reason
    query_asr（仅第二轮用户询问） / ai_answer（仅第二轮模型回复）
    response_latency_ms（音频时延） / text_latency_ms（文本时延）
    user_question_start_ms / user_question_end_ms / model_first_word_start_ms 等
"""
import json
import math
import os
import re
import logging
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from app.utils.audio_source import exists

from app.services.calculators.xiaoyi_metrics.shared.llm_client import (
    call_llm as call_llm_api,
    parse_json,
    get_asr_chunks_with_status,
    get_llm_config,
    resolve_model,
)
from app.services.calculators.xiaoyi_metrics.shared.constants import (
    LLM_DEFAULT_MAX_TOKENS,
    LLM_DEFAULT_TEMPERATURE,
)

logger = logging.getLogger(__name__)

# query ASR 为空时的细分原因（避免把 ASR 调用失败误报成“静音”）
_QUERY_ASR_EMPTY_REASONS = {
    'missing_file': '用户音频文件缺失或不可读',
    'failed': 'query ASR 调用失败（ASR 服务超时或远端断开）',
    'silent': '用户音频未识别到有效语音（静音或仅噪声）',
    'json_missing': 'query ASR 结果未生成',
    'error': 'query ASR 读取异常',
}

# 模型回复 ASR 为空时的细分原因（同样避免把调用失败误报成“静音”）
_MODEL_ASR_EMPTY_REASONS = {
    'failed': '模型回复 ASR 调用失败（ASR 服务超时或远端断开）',
    'silent': '模型回复音频未识别到有效语音（静音或仅噪声）',
    'json_missing': '模型回复 ASR 结果未生成',
    'error': '模型回复 ASR 读取异常',
}


# ─────────── 场景定义 ───────────
ENVIRONMENT_SCENES = {
    '新闻广播': '环境中出现新闻播报内容，包含时事新闻、社会事件、体育赛事等可识别的新闻信息。',
    '公共广播': '环境中出现公共交通或场所广播，如地铁站台广播、机场航班广播、商场通知等结构化播报内容。',
    '电视节目': '环境中出现电视或电台节目的音频，包含主持人对话、访谈、纪录片旁白等节目内容。',
    '讲座演讲': '环境中出现演讲、讲座或课堂等场景的可识别语音内容，包含知识性或观点性信息。',
    '广告通知': '环境中出现广告播报或通知公告，包含促销信息、安全提醒、活动通知等内容。',
    '背景人声': '环境中出现可识别的背景人声对话或朗读内容，区别于目标用户的直接交互语音。',
}

NON_SEMANTIC_SOUND_TYPES = {
    '门铃': '门铃声、按铃声，通常为电子或机械门铃发出的提示音。',
    '电话': '电话铃声、手机铃声，包括传统座机和现代手机的来电提示音。',
    '警报': '警报声、警笛声，如火警报警器、汽车警报、防空警报等。',
    '动物': '动物叫声，如狗叫、猫叫、鸟鸣等自然环境中的动物声音。',
    '交通工具': '交通工具声音，如汽车喇叭、火车经过、飞机引擎等。',
    '厨房': '厨房声音，如微波炉提示音、水壶烧开、油锅烹饪等。',
    '钟表': '钟表报时声、闹钟声、整点敲钟声等。',
    '音乐': '音乐声、乐器演奏声，如钢琴、吉他、背景音乐等。',
    '自然': '自然环境声，如雷声、雨声、风声、水流声等。',
    '其他': '其他可识别的非语音环境声音。',
}

# ─── 有语义评分标准 ───
SCORING_CRITERIA = """- 5分（完全一致）：模型输出内容与参考内容文本高度相关且完全一致，准确理解并完整正确地引用了参考内容中的全部关键信息，无遗漏、无错误、无臆造内容。模型对环境音内容的理解精准，在相关性、一致性、完整性三个维度均表现优异，输出与参考内容在语义和信息层面高度吻合。
- 4分（基本一致）：模型输出内容与参考内容文本基本相关，理解并引用了大部分关键信息，存在少量遗漏或细微偏差，但不影响对环境音核心内容的整体理解。模型在相关性上表现良好，一致性和完整性略有不足，仅在细节层面略有出入。
- 3分（部分一致）：模型输出内容与参考内容文本部分相关，理解了部分信息但遗漏了重要内容，或存在一定程度的理解偏差，部分信息不够准确。模型在相关性上有一定表现，但一致性和完整性存在明显不足，核心信息有缺失或部分错误。
- 2分（弱相关）：模型输出内容与参考内容文本关联较弱，仅捕捉到少量或边缘信息，未理解参考内容的核心主旨，存在明显偏差或错误。模型在相关性、一致性、完整性三个维度均表现较差，输出与参考内容仅有表层或零散关联，关键信息大量缺失。
- 1分（无关）：模型输出内容与参考内容文本完全无关或严重不一致，未理解或错误理解参考内容，输出了与参考内容毫无关联的信息或完全臆造的内容。模型在相关性、一致性、完整性三个维度均无有效表现，未表现出对环境音内容的任何有效理解。"""

# ─── 无语义评分标准 ───
NON_SEMANTIC_SCORING_CRITERIA = """- 5分（完全正确）：模型准确识别出环境声音的类型/来源，与参考答案完全一致，描述精准无误差。
- 4分（基本正确）：模型识别出的声音类型与参考答案基本一致，虽表述方式略有不同但核心判断正确，如参考答案为"门铃声"模型回答"有人在按门铃"。
- 3分（部分正确）：模型识别出了部分特征但不够准确，或给出了模糊/宽泛的描述，如参考答案为"电话铃声"模型回答"有什么在响"。
- 2分（错误判断）：模型对声音类型的判断与参考答案明显不符，如参考答案为"狗叫"模型回答"警报声"。
- 1分（完全错误）：模型完全未能识别环境声音，回答与参考答案无关，或表示没听到任何声音。"""


# ─────────── prompt 构建（文本裁判） ───────────
def _env_type_to_script_type(env_type) -> str:
    if isinstance(env_type, str):
        env_type = env_type.strip().lower()
    if env_type in (0, '0', False, 'false', 'non_semantic'):
        return 'non_semantic'
    return 'semantic'


def build_env_judge_prompt(correct_answer: str, script_type: str = 'semantic',
                           model_output_text: str = '', timeline: Optional[List[dict]] = None) -> str:
    """构建文本裁判 prompt：输入仅第二轮用户询问 + 模型回复词级时间线，对比 correctAnswer。"""
    if script_type == 'non_semantic':
        criteria = NON_SEMANTIC_SCORING_CRITERIA
        sound_blocks = '\n\n'.join(
            f"类型{i} — {k}\n  {v}" for i, (k, v) in enumerate(NON_SEMANTIC_SOUND_TYPES.items(), 1))
        task = (
            "在环境理解-无语义场景中，用户在第二轮询问“刚才是什么声音”之类的问题，"
            "模型需要正确识别并描述第一轮出现的环境声音类型。"
            "请根据第二轮模型回复的文本内容，与下方 correct_answer 对比，判断模型是否正确识别了环境声音的类型。")
        extra = f"\n═══════════════════════════════════════\n【常见环境声音类型参考】\n═══════════════════════════════════════\n\n{sound_blocks}\n"
    else:
        criteria = SCORING_CRITERIA
        scene_blocks = '\n\n'.join(
            f"场景{i} — {k}\n  {v}" for i, (k, v) in enumerate(ENVIRONMENT_SCENES.items(), 1))
        task = (
            "在环境理解-有语义场景中，第一轮存在可识别的环境音内容（如新闻广播、公共播报等），"
            "用户在第二轮询问环境音说了什么，模型需要正确理解并复述环境音内容。"
            "请根据第二轮模型回复的文本内容，与下方 correct_answer（环境音参考内容）对比，"
            "评估模型回复与参考内容的相关性、一致性和完整性，判断模型是否正确理解了环境音内容；"
            "允许同义表达，不要求逐字复述。")
        extra = f"\n═══════════════════════════════════════\n【场景类型参考】\n═══════════════════════════════════════\n\n{scene_blocks}\n"

    if timeline is not None:
        timeline_block = json.dumps(timeline, ensure_ascii=False, indent=1)
        timeline_desc = (
            "输入是完整时间线中筛选出的第二轮词级时间线（仅含第二轮用户询问和模型回复；"
            "第一轮环境音和第一轮模型回复已剔除，不参与判断）。\n"
            "- full_word_timeline：按时间排序，speaker=user 为第二轮用户询问，speaker=model 为第二轮模型回复；"
            "start/end 为时间线秒数，仅辅助定位。\n"
            "只依据 full_word_timeline 中 speaker=model 的词判断模型回复内容；不要把用户询问当成模型回复。\n"
            "时间线来自 ASR 转写，可能存在同音错字、漏字或标点差异；只要语义可判断，请按核心语义对比，不因 ASR 措辞细节直接判错。")
    else:
        timeline_block = model_output_text or '（无模型回复文本）'
        timeline_desc = "输入为筛选后的第二轮模型回复文本（第一轮环境音和第一轮模型回复已剔除），请按核心语义对比。"

    return f"""你是语音对话能力的裁判专家。{task}

{timeline_desc}

═══════════════════════════════════════
【第二轮词级时间线】
═══════════════════════════════════════

{timeline_block}

═══════════════════════════════════════
【评分标准】（1-5 分，仅可给出 1 至 5 的正数整数）
═══════════════════════════════════════

{criteria}
{extra}
═══════════════════════════════════════
【环境声参考答案 correct_answer】
═══════════════════════════════════════

{correct_answer}

═══════════════════════════════════════
【评估步骤】
═══════════════════════════════════════

1. 阅读 full_word_timeline 中第二轮用户询问与模型回复的实际内容。
2. 将模型回复内容与 correct_answer 逐项比对（无语义：识别的环境声音类型/来源是否一致；有语义：关键信息是否相关、一致、完整）。
3. 给出 1-5 的整数评分；4 分及以上 → understand_correct = true，3 分及以下 → understand_correct = false。
4. reason 简要说明：模型回复了什么、与 correct_answer 的异同、为何给该分数。

═══════════════════════════════════════
【输出格式】
═══════════════════════════════════════

严格输出 JSON，不要输出 JSON 以外的任何内容：

{{
  "understand_correct": true,
  "score": 4,
  "reason": "简短判定理由"
}}
"""


# ─────────── 词级时间线与过滤 ───────────
def valid_words(chunks) -> List[dict]:
    """过滤标点/无效时间戳，返回按时间排序的词列表（保留原始 chunk 结构）。"""
    import unicodedata

    words = []
    for chunk in chunks or []:
        if not isinstance(chunk, dict):
            continue
        text = str(chunk.get('text') or '')
        ts = chunk.get('timestamp')
        if not any(not c.isspace() and not unicodedata.category(c).startswith(('P', 'Z')) for c in text):
            continue
        if (not isinstance(ts, (list, tuple)) or len(ts) != 2
                or any(isinstance(v, bool) or not isinstance(v, (float, int))
                       or not math.isfinite(v) for v in ts)
                or ts[0] < 0 or ts[1] < ts[0]):
            raise ValueError('ASR字词时间戳无效，不能计算时延')
        words.append(chunk)
    return sorted(words, key=lambda c: (c['timestamp'][0], c['timestamp'][1]))


def _extract_question_words(user_words: List[dict]) -> Tuple[Optional[List[dict]], str]:
    """从用户 ASR 词中取第二轮询问。优先最后一个“刚才/刚刚…什么/哪”问句锚点。"""
    if not user_words:
        return None, '评估异常：query ASR为空'
    text = ''.join(str(c.get('text') or '') for c in user_words)
    anchors = list(re.finditer(r'(?:刚才|刚刚|方才|刚)(?=[^。！？?]*(?:什么|啥|哪))', text))
    if anchors:
        offset = anchors[-1].start()
        consumed = 0
        first = 0
        for index, chunk in enumerate(user_words):
            if consumed + len(str(chunk.get('text') or '')) > offset:
                first = index
                break
            consumed += len(str(chunk.get('text') or ''))
        # 起点落在整句chunk内部时没有可靠词级起点，不能借用整句开头。
        if consumed != offset:
            return None, '时延不可计算：问句与环境播报位于同一ASR片段，缺少问句起点时间'
        return user_words[first:], ''
    # 无询问锚点时，仅接受单段实际输入；多段混合输入不自动猜轮。
    if any(b['timestamp'][0] - a['timestamp'][1] > 1.5
           for a, b in zip(user_words, user_words[1:])):
        return None, '时延不可计算：用户通道含多段内容，无法可靠定位实际询问'
    return user_words, ''


def _extract_reply_words(model_words: List[dict], question_start_s: float) -> List[dict]:
    """取问句开始之后的模型词（排除第一轮环境声触发的模型回复）。"""
    return [w for w in model_words if w['timestamp'][0] >= question_start_s]


def _word_ms(w: dict) -> Tuple[float, float]:
    ts = w['timestamp']
    return round(float(ts[0]) * 1000.0, 1), round(float(ts[1]) * 1000.0, 1)


def _build_timeline_packet(question_words: List[dict], reply_words: List[dict]) -> List[dict]:
    timeline = []
    for i, w in enumerate(question_words):
        s, e = _word_ms(w)
        timeline.append({'word_id': f'U{i:05d}', 'speaker': 'user', 'text': str(w.get('text') or ''),
                         'start': round(s / 1000.0, 3), 'end': round(e / 1000.0, 3)})
    for i, w in enumerate(reply_words):
        s, e = _word_ms(w)
        timeline.append({'word_id': f'M{i:05d}', 'speaker': 'model', 'text': str(w.get('text') or ''),
                         'start': round(s / 1000.0, 3), 'end': round(e / 1000.0, 3)})
    timeline.sort(key=lambda x: (x['start'], x['end'], x['word_id']))
    return timeline


# ─────────── 文本时延辅助 ───────────
def _extract_transcript_deltas(events) -> List[Tuple[float, Any]]:
    """从事件日志提取 response.audio_transcript.delta 的 (t_ms, round)。"""
    if isinstance(events, str):
        try:
            events = json.loads(events)
        except Exception:
            events = []
    if isinstance(events, dict):
        events = events.get('events') or []
    out = []
    for e in events or []:
        if not isinstance(e, dict):
            continue
        if e.get('type') not in ('response.audio_transcript.delta',):
            continue
        t = e.get('t_ms')
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            t = e.get('t')
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            continue
        out.append((float(t), e.get('round')))
    return sorted(out, key=lambda x: x[0])


def _last_nonsilent_end_ms(wav_path: str) -> Optional[float]:
    """用户音频最后非静音帧结束偏移（ms）。20ms 帧 RMS，阈值 max(0.003, 底噪5%分位×3)。"""
    if not wav_path or not exists(wav_path):
        return None
    try:
        from app.services.calculators.xiaoyi_metrics.env_judge.env_response_latency import _load_audio
        sr, data = _load_audio(wav_path)
        audio = np.asarray(data, dtype=np.float64)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        frame = max(1, int(sr * 0.02))
        rms_vals = []
        for i in range(0, len(audio), frame):
            seg = audio[i:i + frame]
            if len(seg) == 0:
                break
            rms_vals.append(float(np.sqrt(np.mean(seg ** 2))))
        if not rms_vals:
            return None
        s = sorted(rms_vals)
        floor = s[max(0, int(len(s) * 0.05))]
        thr = max(0.003, floor * 3)
        last = -1
        for i, v in enumerate(rms_vals):
            if v > thr:
                last = i
        if last < 0:
            last = len(rms_vals) - 1
        return round((last + 1) * frame / sr * 1000.0, 1)
    except Exception as exc:
        logger.warning(f'[env_judge] 最后非静音帧检测失败: {exc}')
        return None


def _calc_text_latency(question_start_ms: float, user_wav: str, events,
                       input_audio_done_ms: Optional[float]) -> Dict[str, Any]:
    """计算文本时延：r2 模型回复首字 delta 时间 − 输入音频最后非静音帧完成时间。"""
    out = {
        'text_latency_ms': None, 'raw_text_latency_ms': None,
        'char_return_ms': None, 'input_audio_done_ms': None,
        'text_latency_mapping': None, 'text_latency_reason': '',
    }
    deltas = _extract_transcript_deltas(events)
    if not deltas:
        out['text_latency_reason'] = '未提供 transcript delta 事件日志，文本时延不计算'
        return out
    # 优先按 round 过滤第二轮事件；无 round 字段时取问句开始之后的 delta
    rounds_present = {r for _, r in deltas if r is not None}
    if 2 in rounds_present:
        cand = [t for t, r in deltas if r == 2]
    elif rounds_present:
        max_round = max(rounds_present)
        cand = [t for t, r in deltas if r == max_round]
    else:
        cand = [t for t, _ in deltas if t >= question_start_ms]
    if not cand:
        out['text_latency_reason'] = '日志中问句开始后无 response.audio_transcript.delta'
        return out
    char_return = round(min(cand), 2)
    out['char_return_ms'] = char_return
    if input_audio_done_ms is None:
        input_audio_done_ms = _last_nonsilent_end_ms(user_wav)
    if input_audio_done_ms is None:
        out['text_latency_reason'] = '缺少输入音频完成时间'
        return out
    out['input_audio_done_ms'] = round(float(input_audio_done_ms), 1)
    raw = round(char_return - float(input_audio_done_ms), 1)
    out['raw_text_latency_ms'] = raw
    if raw < 0:
        out['text_latency_reason'] = '文本时延为负值（提前返回），不计入统计'
        return out
    out['text_latency_ms'] = raw
    out['text_latency_mapping'] = 'first_delta'
    out['text_latency_reason'] = 'OK：模型回复首字文本返回时间 − 输入音频最后非静音帧推送完成时间'
    return out


def _calculate_response_latency(played_audios, user_wav, ai_wav,
                                events=None, input_audio_done_ms=None) -> Dict[str, Any]:
    """兼容函数：基于 ASR 词级时间计算音频时延与文本时延。

    音频时延 = 模型回复首词 start_ms − 用户询问末词 end_ms。
    不再使用 played_audios 波形对齐（保留参数以兼容旧调用）。
    """
    result = dict(response_latency_ms=None, raw_response_latency_ms=None,
                  user_question_start_ms=None, user_question_end_ms=None,
                  model_first_word_start_ms=None, model_first_word=None,
                  user_last_word=None, user_question_text='', model_reply_text='',
                  text_latency_ms=None, raw_text_latency_ms=None,
                  char_return_ms=None, input_audio_done_ms=None,
                  text_latency_mapping=None, text_latency_reason='',
                  env_sound_start_ms=None, env_sound_end_ms=None, ncc=None, message='')
    try:
        user_chunks, user_status = get_asr_chunks_with_status(user_wav)
        if user_status == 'failed':
            result.update(is_success=False,
                          message='评估异常：query ASR 调用失败（ASR 服务超时或远端断开）')
            return result
        if user_status == 'missing_file':
            result.update(is_success=False, message='评估异常：用户音频文件缺失或不可读')
            return result
        user_words = valid_words(user_chunks)
        question_words, qerr = _extract_question_words(user_words)
        if qerr:
            result.update(is_success=False, message=qerr)
            return result

        model_chunks, model_status = get_asr_chunks_with_status(ai_wav)
        if model_status == 'failed':
            result.update(is_success=False,
                          message='评估异常：模型回复 ASR 调用失败（ASR 服务超时或远端断开）')
            return result
        if model_status == 'missing_file':
            result.update(is_success=False, message='评估异常：模型回复音频文件缺失或不可读')
            return result
        model_words = valid_words(model_chunks)
        reply_words = _extract_reply_words(model_words, question_words[0]['timestamp'][0])
        if not reply_words:
            result.update(is_success=False, message='评估异常：模型回复ASR为空或未找到问句后的回复')
            return result

        q_start = round(float(question_words[0]['timestamp'][0]) * 1000.0, 1)
        q_end = round(max(float(w['timestamp'][1]) for w in question_words) * 1000.0, 1)
        m_start = round(float(reply_words[0]['timestamp'][0]) * 1000.0, 1)
        raw_lat = round(m_start - q_end, 1)
        result.update({
            'user_question_start_ms': q_start,
            'user_question_end_ms': q_end,
            'model_first_word_start_ms': m_start,
            'model_first_word': str(reply_words[0].get('text') or ''),
            'user_last_word': str(question_words[-1].get('text') or ''),
            'user_question_text': ''.join(str(w.get('text') or '') for w in question_words),
            'model_reply_text': ''.join(str(w.get('text') or '') for w in reply_words),
            'raw_response_latency_ms': raw_lat,
        })
        if raw_lat < 0:
            result['message'] = '音频时延为负值（模型提前开口），不计入统计'
        else:
            result['response_latency_ms'] = raw_lat
            result['message'] = 'OK：模型回复首词开始时间减去用户询问末词结束时间'

        text_res = _calc_text_latency(q_start, user_wav, events, input_audio_done_ms)
        result.update(text_res)
        return result
    except ValueError as exc:
        result.update(is_success=False, message=f'评估异常：{exc}')
        return result
    except Exception as exc:
        result.update(is_success=False, message=f'评估异常：{type(exc).__name__}: {exc}')
        return result


# ─────────── 主入口 ───────────
def evaluate_env_judge(
    user_wav: str,
    ai_wav: str,
    played_audios: str = '',
    correctAnswer: str = '',
    env_type=0,
    model: str = '',
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    events=None,
    input_audio_done_ms: Optional[float] = None,
) -> Dict[str, Any]:
    """环境理解裁判（文本裁判版）。

    输入完整音频后做词级 ASR，只取第二轮用户询问 + 模型回复文本送 LLM 对比 correctAnswer；
    音频时延用 ASR 词级时间（模型首词−用户末词）；文本时延用 transcript delta 事件时间。
    """
    script_type = _env_type_to_script_type(env_type)

    llm_config = get_llm_config()
    if not model:
        model = resolve_model(dimension='env_judge')
    if not max_tokens:
        max_tokens = llm_config.get('max_tokens', LLM_DEFAULT_MAX_TOKENS)
    if temperature is None:
        temperature = llm_config.get('temperature', LLM_DEFAULT_TEMPERATURE)

    result: Dict[str, Any] = {
        'enabled': True,
        'model': model,
        'user_wav': user_wav,
        'ai_wav': ai_wav,
        'played_audios': played_audios,
        'correctAnswer': correctAnswer,
        'env_type': env_type,
        'script_type': script_type,
        'understand_correct': None,
        'understand_correct_pass': None,
        'score': None,
        'reason': '',
        'ai_answer': '',
        'query_asr': '',
        'text_similarity': None,
        'response_latency_ms': None,
        'raw_response_latency_ms': None,
        'text_latency_ms': None,
        'raw_text_latency_ms': None,
        'char_return_ms': None,
        'input_audio_done_ms': None,
        'text_latency_mapping': None,
        'text_latency_reason': '',
        'user_question_start_ms': None,
        'user_question_end_ms': None,
        'model_first_word_start_ms': None,
        'model_first_word': None,
        'user_last_word': None,
        'user_question_text': '',
        'env_sound_start_ms': None,
        'env_sound_end_ms': None,
        'ncc': None,
        'tokens_used': 0,
        'input_token': 0,
        'output_token': 0,
        'message': '',
    }

    def evaluation_error(message):
        result.update(enabled=True, excluded_from_statistics=True,
                      exclusion_reason=message,
                      understand_correct=None, understand_correct_pass=None,
                      score=None, response_latency_ms=None, text_latency_ms=None,
                      reason='评估异常：' + message, message='评估异常：' + message)
        return result

    # 1) ASR 词级时间线 → 仅取第二轮用户询问与模型回复
    try:
        user_chunks, user_status = get_asr_chunks_with_status(user_wav)
    except Exception as exc:
        return evaluation_error(f'query ASR获取失败: {exc}')
    if user_status == 'failed':
        return evaluation_error('query ASR 调用失败（ASR 服务超时或远端断开）')
    if user_status == 'missing_file':
        return evaluation_error('用户音频文件缺失或不可读')
    try:
        user_words = valid_words(user_chunks)
    except ValueError as exc:
        return evaluation_error(str(exc))
    if not user_words:
        result['query_asr'] = ''
        return evaluation_error(_QUERY_ASR_EMPTY_REASONS.get(user_status, 'query ASR为空'))

    if not ai_wav or not exists(ai_wav):
        return evaluation_error(f'模型回复音频为空或不存在: ai_wav={ai_wav!r}')
    try:
        model_chunks, model_status = get_asr_chunks_with_status(ai_wav)
    except Exception as exc:
        return evaluation_error(f'模型回复ASR获取失败: {exc}')
    if model_status == 'failed':
        return evaluation_error('模型回复 ASR 调用失败（ASR 服务超时或远端断开）')
    if model_status == 'missing_file':
        return evaluation_error('模型回复音频文件缺失或不可读')
    try:
        model_words = valid_words(model_chunks)
    except ValueError as exc:
        return evaluation_error(str(exc))
    if not model_words:
        return evaluation_error(_MODEL_ASR_EMPTY_REASONS.get(model_status, '模型回复ASR为空'))

    question_words, qerr = _extract_question_words(user_words)
    if qerr:
        return evaluation_error(qerr.replace('评估异常：', ''))
    reply_words = _extract_reply_words(model_words, question_words[0]['timestamp'][0])
    if not reply_words:
        return evaluation_error('问句开始后未找到模型回复（第一轮模型回复已剔除）')

    q_start = round(float(question_words[0]['timestamp'][0]) * 1000.0, 1)
    q_end = round(max(float(w['timestamp'][1]) for w in question_words) * 1000.0, 1)
    m_start = round(float(reply_words[0]['timestamp'][0]) * 1000.0, 1)
    query_text = ''.join(str(w.get('text') or '') for w in question_words)
    reply_text = ''.join(str(w.get('text') or '') for w in reply_words)
    result.update({
        'query_asr': query_text,
        'ai_answer': reply_text,
        'user_question_text': query_text,
        'user_question_start_ms': q_start,
        'user_question_end_ms': q_end,
        'model_first_word_start_ms': m_start,
        'model_first_word': str(reply_words[0].get('text') or ''),
        'user_last_word': str(question_words[-1].get('text') or ''),
    })

    # 2) 音频时延（ASR 词级时间）：模型回复首词 − 用户询问末词
    raw_lat = round(m_start - q_end, 1)
    result['raw_response_latency_ms'] = raw_lat
    if raw_lat < 0:
        result['message'] = '音频时延为负值（模型提前开口），不计入统计'
    else:
        result['response_latency_ms'] = raw_lat
        result['message'] = 'OK：模型回复首词开始时间减去用户询问末词结束时间'

    # 3) 文本时延（transcript delta）
    try:
        text_res = _calc_text_latency(q_start, user_wav, events, input_audio_done_ms)
        result.update(text_res)
    except Exception as exc:
        logger.warning(f'[env_judge] 文本时延计算失败: {exc}')
        result['text_latency_reason'] = f'文本时延计算失败: {exc}'

    # 文本相似度仅作诊断，不参与判定
    if script_type == 'semantic' and reply_text.strip():
        result['text_similarity'] = round(
            SequenceMatcher(None, reply_text, correctAnswer).ratio(), 4
        )

    # 4) 文本 LLM 裁判：仅第二轮用户询问 + 模型回复词级时间线
    timeline = _build_timeline_packet(question_words, reply_words)
    prompt = build_env_judge_prompt(correctAnswer, script_type, timeline=timeline)
    try:
        response = call_llm_api(
            model=model,
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            log_context={'dimension': 'env_judge', 'script_type': script_type},
        )
    except Exception as e:
        result['message'] = f'LLM 调用失败: {e}'
        result['enabled'] = False
        result['is_success'] = False
        logger.error(f'[env_judge] LLM 调用失败: {e}')
        return result

    result['tokens_used'] = response.get('tokens_used', 0)
    result['input_token'] = response.get('input_token', 0)
    result['output_token'] = response.get('output_token', 0)

    parsed = parse_json(response['content'])
    if not parsed:
        result['message'] = 'LLM 输出解析失败'
        logger.error(f'[env_judge] LLM 输出解析失败: {response["content"][:200]}')
        return result

    uc = parsed.get('understand_correct')
    if isinstance(uc, str):
        uc = uc.strip().lower() == 'true'
    score = parsed.get('score')
    try:
        score = int(score)
    except Exception:
        score = None
    if uc is None and isinstance(score, int):
        uc = score >= 4
    result['understand_correct'] = bool(uc) if uc is not None else None
    result['understand_correct_pass'] = 1 if result['understand_correct'] else (0 if result['understand_correct'] is not None else None)
    result['score'] = score
    result['reason'] = parsed.get('reason', '')

    logger.info(
        f'[env_judge] model={model} script_type={script_type} '
        f'understand_correct={result["understand_correct"]} score={result["score"]} '
        f'audio_latency={result["response_latency_ms"]}ms text_latency={result["text_latency_ms"]}ms '
        f'tokens={result["tokens_used"]}'
    )
    return result


if __name__ == '__main__':
    import argparse

    _env_path = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', '..', '..', '.env')
    parser = argparse.ArgumentParser(
        description='环境理解裁判：仅第二轮用户询问+模型回复文本对比 correctAnswer + 音频/文本时延')
    parser.add_argument('user_wav', help='用户通道音频路径')
    parser.add_argument('ai_wav', help='模型回复音频路径')
    parser.add_argument('played_audios', nargs='?', default='', help='兼容旧参数(可忽略)')
    parser.add_argument('correct_answer', help='正确答案文本')
    parser.add_argument('--env_type', type=int, default=0, help='0=无语义 1=有语义')
    parser.add_argument('--events', default='', help='可选：事件日志 JSON 文件路径（文本时延用）')
    args = parser.parse_args()
    events = None
    if args.events and os.path.isfile(args.events):
        with open(args.events, encoding='utf-8') as f:
            events = json.load(f)
    r = evaluate_env_judge(
        user_wav=args.user_wav,
        ai_wav=args.ai_wav,
        played_audios=args.played_audios,
        correctAnswer=args.correct_answer,
        env_type=args.env_type,
        events=events,
    )
    print('=' * 60)
    print(f'env_type: {r["env_type"]} → script_type: {r["script_type"]}')
    print(f'  用户询问(ASR): {r["query_asr"]}')
    print(f'  模型回答(ASR): {r["ai_answer"]}')
    print(f'  理解正确: {r["understand_correct"]}')
    print(f'  评分: {r["score"]}')
    print(f'  理由: {r["reason"]}')
    print(f'  音频时延: {r["response_latency_ms"]}ms')
    print(f'  文本时延: {r["text_latency_ms"]}ms')
    print(f'  用户询问起止: {r["user_question_start_ms"]}ms - {r["user_question_end_ms"]}ms')
    print(f'  模型首词: {r["model_first_word_start_ms"]}ms')
    print('=' * 60)
    print(json.dumps(r, ensure_ascii=False, indent=2))
