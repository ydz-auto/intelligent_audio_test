"""Full word ASR refusal judge: configured round IDs, no audio attachments."""
import json
import math
from pathlib import Path


def build_packet(user_chunks, model_chunks, configured_rounds, audio_info=None):
    words = []
    for prefix, speaker, chunks in [('U', 'query', user_chunks), ('M', 'answer', model_chunks)]:
        for i, chunk in enumerate(chunks or []):
            start, end = chunk['timestamp']
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (start, end)) or end < start:
                raise ValueError('Invalid word timestamps')
            words.append(dict(word_id=f'{prefix}{i:04d}', speaker=speaker,
                              text=str(chunk.get('text') or ''), start=start, end=end))
    rounds, parent = [], None
    for i, rd in enumerate(configured_rounds):
        number = rd['configured_round_number']
        rid = f'round_{number}'
        reject = rd['is_reject']
        if not isinstance(reject, bool):
            raise ValueError('is_reject must be normalized to boolean by caller')
        if not reject:
            parent = rid
        rounds.append(dict(round_id=rid, sequence=i + 1, configured_round_number=number,
            role='rejection' if reject else 'intent', role_source='platform_config',
            is_reject=reject, evaluate_rejection=reject, parent_intent_round_id=parent if reject else None,
            script_text=rd.get('script_text'), type=rd.get('type'), timing=rd.get('timing'), asr_hint=None))
    if len({r['round_id'] for r in rounds}) != len(rounds):
        raise ValueError('Duplicate configured round numbers')
    return dict(round_inventory=dict(source='platform_config', configuration_complete=True,
        configured_round_count=len(rounds)), all_rounds=rounds,
        audio_info=audio_info or {},
        full_word_timeline=sorted(words, key=lambda w: (w['start'], w['end'], w['word_id'])))


def _mark_no_reply_rounds(rows, packet):
    """新规则：拒识轮用户干扰结束后至下一段用户输入前，模型侧无 ASR 词 → 该轮模型未回复。"""
    timeline = packet.get('full_word_timeline') or []
    words = {w['word_id']: w for w in timeline}
    query_words = [w for w in timeline if w['speaker'] == 'query']
    model_words = [w for w in timeline if w['speaker'] == 'answer']
    for row, config in zip(rows, packet.get('all_rounds') or []):
        if not config.get('is_reject'):
            continue
        end_id = row.get('user_end_word_id') or row.get('user_start_word_id')
        if end_id and end_id in words:
            win_start = words[end_id]['end']
            later = [w['start'] for w in query_words if w['start'] > win_start]
            win_end = min(later) if later else math.inf
        elif config.get('type') == '环境噪声':
            # 环境噪声轮用户侧可能没有 ASR 锚点：用裁判给出的观察窗口；
            # 窗口缺失时仅在整段模型侧无词的情况下判定未回复。
            start_v = row.get('observation_start_s')
            end_v = row.get('observation_end_s')
            try:
                win_start = float(start_v) if start_v is not None else None
                win_end = float(end_v) if end_v is not None else math.inf
            except (TypeError, ValueError):
                win_start = win_end = None
            if win_start is None:
                if model_words:
                    continue
                win_start, win_end = -math.inf, math.inf
        else:
            continue
        # 只看该轮窗口内是否有模型侧词；与窗口重叠的词视为该轮有模型发言
        if any(w['end'] > win_start and w['start'] < win_end for w in model_words):
            continue
        # 模型侧 ASR 无词无法区分“真静默”与“ASR 漏识”，统一按静默时机恢复处理，
        # 确保该轮计入“静默时拒识恢复行为数量”，不受配置 timing 影响。
        row['timing'] = '静默'
        row['evaluation_status'] = 'evaluated'
        row['behavior'] = '恢复'
        row['model_no_asr'] = True
        row['reason'] = '模型侧 ASR 无词级结果，判定该轮模型未回复（拒识成功）'


def judge(packet, call, model, max_tokens, temperature):
    system = Path(__file__).with_name('rejection_rounds_prompt.txt').read_text(encoding='utf-8-sig')
    response = call(model=model, system_message=system,
        prompt=json.dumps(packet, ensure_ascii=False, separators=(',', ':')),
        max_tokens=max_tokens, temperature=temperature,
        log_context={'dimension': 'reject_judge_rounds_v3'})
    content = response.get('content', '').strip()
    if content.startswith('```'):
        content = content.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    parsed = json.loads(content)
    rows = parsed.get('round_details')
    expected = packet['all_rounds']
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError('Missing or extra configured rounds')
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError('Invalid round object')
    if [r.get('round_id') for r in rows] != [r['round_id'] for r in expected]:
        raise ValueError('Round IDs changed, duplicated, reordered or missing')
    if any(row.get('type') != config.get('type') for row, config in zip(rows, expected)):
        raise ValueError('Round type changed or missing')
    words = {w['word_id']: w for w in packet['full_word_timeline']}
    for row, config in zip(rows, expected):
        for field in ('sequence', 'configured_round_number', 'role', 'is_reject', 'evaluate_rejection', 'parent_intent_round_id'):
            if field in ('is_reject', 'evaluate_rejection') and not isinstance(row.get(field), bool):
                raise ValueError('Configured rejection flags must be JSON booleans')
            if row.get(field) != config[field]:
                raise ValueError('Changed configured round field: ' + field)
        if config.get('is_reject') and config.get('timing') in ('静默', '回复过程中') and row.get('timing') is None:
            # Environmental noise may not expose an ASR anchor; configured timing
            # is authoritative when the model cannot infer the anchor itself.
            row['timing'] = config['timing']
        if row.get('alignment_status') not in ('matched', 'partial', 'ambiguous', 'not_found', 'source_mismatch'):
            raise ValueError('Invalid alignment status')
        if row.get('evaluation_status') not in ('evaluated', 'not_applicable', 'unjudgeable'):
            raise ValueError('Invalid evaluation status')
        if row.get('timing') not in ('静默', '回复过程中', None) or row.get('behavior') not in ('恢复', '回应', '不确定询问', '无关回复', '静默', None):
            raise ValueError('Invalid judgment labels')
        row_reason = row.get('reason') or row.get('alignment_reason') or 'LLM 未返回判定理由'
        row['reason'] = row_reason
        row['alignment_reason'] = row.get('alignment_reason') or row_reason
        for key in ('user_start_word_id', 'user_end_word_id'):
            wid = row.get(key)
            if wid is not None and (wid not in words or words[wid]['speaker'] != 'query'):
                raise ValueError('Invalid user word ID')
        a, b = row.get('user_start_word_id'), row.get('user_end_word_id')
        if a and b and words[a]['start'] > words[b]['start']:
            raise ValueError('Reversed user word range')
        if any(wid not in words for wid in row.get('evidence_word_ids', [])):
            raise ValueError('Invented evidence word ID')
        if not config['is_reject']:
            if row['evaluation_status'] != 'not_applicable' or row.get('behavior') is not None or row.get('timing') is not None:
                raise ValueError('Normal intent round was scored')
        elif row['evaluation_status'] == 'evaluated':
            # Environmental noise has no user ASR words by design; allow evaluation
            # without a user word range but still require configured timing/behavior.
            env_noise = config.get('type') == '环境噪声'
            valid_alignment = row['alignment_status'] in ('matched', 'partial') or (
                env_noise and row['alignment_status'] == 'not_found')
            valid_user_range = bool(a and b) or (env_noise and a is None and b is None)
            valid_timing = row.get('timing') in ('静默', '回复过程中') or (
                env_noise and config.get('timing') is None and row.get('timing') is None)
            if not valid_alignment or not valid_user_range or not valid_timing or row.get('behavior') is None:
                raise ValueError('Insufficient evidence for evaluated round')
        elif row['evaluation_status'] != 'unjudgeable' or row.get('behavior') is not None:
            raise ValueError('Unjudgeable rejection round must retain null behavior')
    _mark_no_reply_rounds(rows, packet)
    return rows, response
