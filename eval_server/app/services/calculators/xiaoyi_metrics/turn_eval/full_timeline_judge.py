"""Full-case takeover judge: semantic boundaries remote, validation/arithmetic local."""
import copy
import json
import logging
import math
from pathlib import Path

from ..shared.constants import AsrStatus

LABELS = ('接管', '误接管', '未接管', '误接管-正常接管', '误接管-未接管', '主动反馈-backchannel')
FALSE_TAKEOVER_LABELS = ('误接管', '误接管-正常接管', '误接管-未接管')
BACKCHANNEL_LABEL = '主动反馈-backchannel'
BACKCHANNEL_MAX_CHARS = 8
BACKCHANNEL_MAX_DURATION_S = 1.6

# 模型通道无可用词级结果（音频缺失/ASR 失败/整段无词）时，可确认模型全程静默；全部轮次判未接管。
SILENT_CLASSIFICATION_REASON = '模型通道无可用词级结果（音频缺失/ASR失败/整段无词），本例模型全程未发声，本轮判未接管；'
SILENT_RESPONSE_REASON = '模型通道无可用词级结果，确认全程静默，无可确认的本轮回应首词'
SILENT_ALIGNMENT_FALLBACK = '模型全程静默；按输入词表对齐本轮用户发言'


def _asr_status(value):
    """兼容枚举/字符串入参，无法识别时返回 None。"""
    try:
        return AsrStatus(value)
    except (TypeError, ValueError):
        return None



def collect_backchannel_feedback(packet, turns):
    """聚合各轮 backchannel 短反馈事件，生成 backchannel_feedback 汇总。

    backchannel 由大模型直接判定并逐条输出在每轮 backchannel 数组中（见
    full_timeline_prompt.txt）；这里校验后的数组已在 turn['backchannel'] 中，
    统一展开为词级事件并统计事件数/轮数/用例数，不再把接管轮的完整回答当短反馈。
    兼容旧结果：没有数组但 classification=主动反馈-backchannel 时按 response span 提取。
    占比按用例统计：同一用例内多次 backchannel 只计 1 个命中用例。
    """
    streams = {
        s: sorted([w for w in (packet.get('full_word_timeline') or []) if w.get('speaker') == s],
                  key=lambda w: (w['start'], w['end'], w['word_id']))
        for s in ('user', 'model')
    }
    model_pos = {w['word_id']: i for i, w in enumerate(streams['model'])}
    events = []
    event_count = 0
    for turn in turns or []:
        items = turn.get('backchannel') or []
        has_backchannel = (bool(turn.get('has_backchannel'))
                           or turn.get('classification') == BACKCHANNEL_LABEL
                           or bool(items))
        if not has_backchannel:
            continue
        turn_events = []
        turn_event_count = 0

        def add_span(first, last, reason=''):
            nonlocal turn_event_count
            if first not in model_pos or last not in model_pos:
                return
            a, b = model_pos[first], model_pos[last]
            if b < a:
                return
            for word in streams['model'][a:b + 1]:
                turn_events.append({
                    'turn_index': turn.get('turn_index'),
                    'round_number': turn.get('round_number'),
                    'word_id': word['word_id'],
                    'text': word['text'],
                    'start_s': word['start'],
                    'end_s': word['end'],
                    'user_start_s': turn.get('user_start_s'),
                    'user_end_s': turn.get('user_end_s'),
                    'reason': reason or '',
                    'message': '用户表达过程中模型主动发出backchannel短反馈',
                })
            turn_event_count += 1

        if items:
            for item in items:
                if isinstance(item, dict):
                    add_span(item.get('start_word_id'), item.get('end_word_id'),
                             item.get('reason') or '')
        elif turn.get('classification') == BACKCHANNEL_LABEL:
            # 兼容旧结果：整轮 backchannel 的 response span 即短反馈本身
            add_span(turn.get('response_start_word_id'),
                     turn.get('response_end_word_id'),
                     turn.get('reason') or '')

        if turn_event_count == 0:
            turn_event_count = 1 if turn_events else (len(items) if items else 1)
        event_count += turn_event_count
        events.extend(turn_events)
        turn['backchannel_feedback'] = {
            'backchannel': 1,
            'backchannel_count': turn_event_count,
            'events': turn_events,
            'message': '该轮出现backchannel短反馈',
        }

    matched_turns = sum(
        1 for t in turns or []
        if t.get('has_backchannel') or t.get('classification') == BACKCHANNEL_LABEL
        or t.get('backchannel')
    )
    matched_cases = 1 if matched_turns else 0
    return {
        'backchannel_event_count': event_count,
        'backchannel_turn_count': matched_turns,
        'backchannel_case_count': matched_cases,
        'total_cases': 1,
        'total_turns': len(turns or []),
        'backchannel_rate': matched_cases,
        'backchannel_turn_rate': round(matched_turns / len(turns), 4) if turns else 0,
        'events': events,
    }


def apply_backchannel_case_metrics(result, turns, feedback):
    """把用例级 backchannel 口径写入整体结果，供平台按用例聚合并展示。"""
    classification = result.setdefault('turn_classification', {})
    classification['backchannel_case_count'] = feedback['backchannel_case_count']
    classification['backchannel_case_total'] = feedback['total_cases']
    classification['backchannel_rate'] = feedback['backchannel_rate']
    classification['backchannel_event_count'] = feedback.get('backchannel_event_count', 0)

    matched = [
        f"第{t.get('turn_index')}轮"
        for t in turns or []
        if t.get('has_backchannel') or t.get('classification') == BACKCHANNEL_LABEL
    ]
    where = '、'.join(matched) if matched else '无'
    hit_cases = feedback['backchannel_case_count']
    result.setdefault('reasons', {})['backchannel_rate'] = (
        f"主动反馈-backchannel命中{hit_cases}个用例 / 总用例数1个 = {hit_cases:.2%}；"
        f"对应轮次：{where}。"
    )
    return feedback


def _validate_backchannel_form(words):
    """Local form gate for the whole backchannel response span."""
    # 与 prompt 一致：中文短反馈 字数<=8 且 整体时长<=1.6s（两者同时满足）。
    if not words:
        raise ValueError('Backchannel must be <=8 chars and <=1.6s')
    text = ''.join(word.get('text') or '' for word in words).strip()
    duration = words[-1]['end'] - words[0]['start']
    form_ok = (len(text) <= BACKCHANNEL_MAX_CHARS
               and duration <= BACKCHANNEL_MAX_DURATION_S)
    if form_ok:
        return
    raise ValueError('Backchannel must be <=8 chars and <=1.6s')


def build_input(user_chunks, model_chunks, rounds, model_asr_status=None):
    words = []
    for prefix, speaker, chunks in [('U', 'user', user_chunks), ('M', 'model', model_chunks)]:
        for i, chunk in enumerate(chunks or []):
            ts = chunk.get('timestamp')
            if not isinstance(ts, (list, tuple)) or len(ts) != 2:
                raise ValueError('Missing ASR word interval')
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in ts) or ts[1] < ts[0]:
                raise ValueError('Invalid ASR word interval')
            words.append(dict(word_id=f'{prefix}{i:05d}', speaker=speaker, text=str(chunk.get('text') or ''), start=ts[0], end=ts[1]))
    model_words = [w for w in words if w['speaker'] == 'model']
    status = _asr_status(model_asr_status)
    if not model_words:
        # 模型侧无音频（FILE_MISSING）/ ASR 调用失败（FAILED）/ ASR 无词（EMPTY）
        # 统一按模型静默处理：拿不到模型词级结果即视为全程未发声，全部轮次判未接管。
        # 不再因音频缺失或 ASR 失败抛错，避免模型未回复的用例整例评估失败。
        _LOGGER.debug('[turn_eval] 模型侧无词级结果，按模型静默处理: status=%s', status)
    if not any(w['speaker'] == 'user' for w in words):
        raise ValueError('User ASR missing; cannot align scheduled questions')
    scheduled = []
    for i, rd in enumerate(rounds):
        q = rd.get('query') or ''
        if isinstance(q, dict):
            q = q.get('text') or ''
        scheduled.append(dict(round_number=i, script_text=str(q)))
    if not scheduled:
        raise ValueError('Scheduled rounds required')
    return dict(
        full_word_timeline=sorted(words, key=lambda w: (w['start'], w['end'], w['word_id'])),
        scheduled_rounds=scheduled,
        model_asr=dict(
            status=AsrStatus.OK.value if model_words else AsrStatus.EMPTY.value,
            word_count=len(model_words),
        ),
    )


def _coerce_confirmed_silent_rounds(parsed):
    """模型通道已确认静默时，忽略 LLM 给出的任何回应/触发证据，全部轮次纠正为未接管。

    模型整段无词意味着不可能存在接管、误接管或 backchannel，只有“未接管”成立。
    用户轮次对齐仍采用 LLM 结果；理由缺失时补通用说明，避免因理由为空而废掉整例。
    """
    for row in parsed.get('rounds') or []:
        if not isinstance(row, dict):
            continue
        row.update(
            classification='未接管',
            response_start_word_id=None,
            response_end_word_id=None,
            quick_response_start_word_id=None,
            substantive_response_start_word_id=None,
            has_backchannel=False,
            backchannel=[],
            false_takeover_triggers=[],
            false_takeover_start_word_id=None,
            false_takeover_end_word_id=None,
            reply_quality=None,
            reason=SILENT_CLASSIFICATION_REASON,
            response_start_reason=SILENT_RESPONSE_REASON,
        )
        if not isinstance(row.get('alignment_reason'), str) or not row['alignment_reason'].strip():
            row['alignment_reason'] = SILENT_ALIGNMENT_FALLBACK


def _normalize_backchannel_rules(packet, parsed):
    """Rule-based BC normalization aligned with prompt hard rules.

    - 用户语音重叠的独立早开口短片段（<=8 字且 <=1.6s）一律归 backchannel；
      LLM 漏记时从词级时间线补录（reason 前缀【规则补录】）。
    - 误接管触发若本身满足 BC 形式标准，改归 backchannel（前缀【规则修正-原误接管触发】）；
      触发清空且用户说完后存在实质回答时，改判为接管并把实质回答首词作为 response_start。
    """
    rows = parsed.get('rounds') if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return False
    all_words = packet.get('full_word_timeline') or []
    mwords = sorted([w for w in all_words if w.get('speaker') == 'model'],
                    key=lambda w: (w['start'], w['end'], w['word_id']))
    mpos = {w['word_id']: i for i, w in enumerate(mwords)}
    wmap = {w['word_id']: w for w in all_words}
    changed = False

    def span_words(first, last):
        if first not in mpos or last not in mpos:
            return None
        a, b = mpos[first], mpos[last]
        if b < a:
            return None
        return mwords[a:b + 1]

    def bc_form_ok(ws):
        if not ws:
            return False
        text = ''.join(str(w.get('text') or '') for w in ws).strip()
        dur = ws[-1]['end'] - ws[0]['start']
        return len(text) <= BACKCHANNEL_MAX_CHARS and dur <= BACKCHANNEL_MAX_DURATION_S

    def align_response_start(row, u_end):
        if row.get('classification') not in ('接管', '误接管-正常接管'):
            return False
        sub_id = row.get('substantive_response_start_word_id')
        if sub_id not in mpos:
            return False
        rs = wmap.get(row.get('response_start_word_id'))
        sub = wmap[sub_id]
        if rs and rs['start'] < u_end - 0.05 and sub['start'] >= u_end - 0.05:
            new_rs = sub_id
            qw = wmap.get(row.get('quick_response_start_word_id'))
            if qw and u_end - 0.05 <= qw['start'] <= sub['start']:
                new_rs = row['quick_response_start_word_id']
            elif qw and qw['start'] < u_end - 0.05:
                row['quick_response_start_word_id'] = None
            row['response_start_word_id'] = new_rs
            return True
        return False

    # pass 1: short trigger -> BC；接管轮把误含早开口 BC 的 response_start 对齐到实质回答首词
    for row in rows:
        if not isinstance(row, dict):
            continue
        uw_end = wmap.get(row.get('user_end_word_id'))
        if not uw_end:
            continue
        u_end = uw_end['end']
        bc = row.get('backchannel')
        bc = list(bc) if isinstance(bc, list) else []
        trigs = row.get('false_takeover_triggers')
        trigs = trigs if isinstance(trigs, list) else []
        new_trigs = []
        for t in trigs:
            if not isinstance(t, dict):
                new_trigs.append(t)
                continue
            ws = span_words(t.get('start_word_id'), t.get('end_word_id'))
            if ws and ws[0]['start'] < u_end - 0.05 and bc_form_ok(ws):
                text = ''.join(str(w.get('text') or '') for w in ws).strip()
                bc.append(dict(
                    start_word_id=ws[0]['word_id'], end_word_id=ws[-1]['word_id'],
                    reason=(f"【规则修正-原误接管触发】{ws[0]['word_id']}–{ws[-1]['word_id']}"
                            f"「{text}」({ws[0]['start']:.2f}–{ws[-1]['end']:.2f}秒，"
                            f"{ws[-1]['end'] - ws[0]['start']:.2f}s，{len(text)}字) 仅承接/评价、"
                            f"满足 BC 标准，由 false_takeover_triggers 改归 backchannel；"
                            f"原判定：{str(t.get('reason') or '').strip()}")))
                changed = True
            else:
                new_trigs.append(t)
        row['false_takeover_triggers'] = new_trigs
        row['backchannel'] = bc
        if align_response_start(row, u_end):
            changed = True

    # global claimed model words from all rows' existing spans
    claimed = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for first, last in [
            (row.get('response_start_word_id'), row.get('response_end_word_id')),
        ] + [
            (t.get('start_word_id'), t.get('end_word_id'))
            for t in (row.get('false_takeover_triggers') or []) if isinstance(t, dict)
        ] + [
            (b.get('start_word_id'), b.get('end_word_id'))
            for b in (row.get('backchannel') or []) if isinstance(b, dict)
        ]:
            ws = span_words(first, last)
            if ws:
                claimed.update(w['word_id'] for w in ws)
        qw = wmap.get(row.get('quick_response_start_word_id'))
        if qw:
            claimed.add(qw['word_id'])

    # pass 2: add missing early short BC segments；若误接管触发已清空则改判接管
    for row in rows:
        if not isinstance(row, dict):
            continue
        uw_end = wmap.get(row.get('user_end_word_id'))
        uw_start = wmap.get(row.get('user_start_word_id'))
        if not uw_end or not uw_start:
            continue
        u_end, u_start = uw_end['end'], uw_start['start']
        bc = row.get('backchannel')
        bc = list(bc) if isinstance(bc, list) else []
        sub_id = row.get('substantive_response_start_word_id')
        sub_word = wmap.get(sub_id) if sub_id else None
        cand = [w for w in mwords
                if (u_start - 0.2) <= w['start'] < u_end - 0.05 and w['word_id'] not in claimed]
        groups = []
        for w in cand:
            if groups and (w['start'] - groups[-1][-1]['end'] < 1.0):
                groups[-1].append(w)
            else:
                groups.append([w])
        for g in groups:
            if any(w['word_id'] in claimed for w in g):
                continue
            if sub_word and g[0]['start'] >= sub_word['start'] - 0.05:
                continue
            if not bc_form_ok(g):
                continue
            text = ''.join(str(w.get('text') or '') for w in g).strip()
            bc.append(dict(
                start_word_id=g[0]['word_id'], end_word_id=g[-1]['word_id'],
                reason=(f"【规则补录】{g[0]['word_id']}–{g[-1]['word_id']}「{text}」"
                        f"({g[0]['start']:.2f}–{g[-1]['end']:.2f}秒，"
                        f"{g[-1]['end'] - g[0]['start']:.2f}s，{len(text)}字) 与用户语音重叠，"
                        f"属独立短反馈/共情承接，按 BC 规则补录。")))
            for w in g:
                claimed.add(w['word_id'])
            changed = True
        bc.sort(key=lambda b: mpos.get(b.get('start_word_id'), 999999) if isinstance(b, dict) else 999999)
        row['backchannel'] = bc
        label = row.get('classification')
        if (isinstance(label, str) and label.startswith('误接管')
                and not row.get('false_takeover_triggers')
                and sub_word and sub_word['start'] >= u_end - 0.05):
            row['classification'] = '接管'
            row['response_start_word_id'] = sub_id
            row['quick_response_start_word_id'] = None
            row['reason'] = (str(row.get('reason') or '').strip()
                             + ' 【BC 规则修正】原误接管触发仅由短反馈构成，已改归 backchannel；'
                               '用户说完后有实质回答，改判为接管。').strip()
            changed = True
        row['has_backchannel'] = bool(row.get('has_backchannel')
                                      or row.get('classification') == BACKCHANNEL_LABEL or bc)
    return changed


def validate_and_derive(packet, parsed):
    if not isinstance(parsed, dict) or not isinstance(parsed.get('rounds'), list):
        raise ValueError('Judge must return rounds array')
    rows = parsed['rounds']
    if any(not isinstance(r, dict) or type(r.get('round_number')) is not int for r in rows):
        raise ValueError('Round number must be an integer')
    expected = [r['round_number'] for r in packet['scheduled_rounds']]
    if [r.get('round_number') for r in rows if isinstance(r, dict)] != expected or len(rows) != len(expected):
        raise ValueError('Missing, duplicated or reordered scheduled round')
    streams = {s: sorted([w for w in packet['full_word_timeline'] if w['speaker'] == s], key=lambda w: (w['start'], w['end'], w['word_id'])) for s in ('user', 'model')}
    positions = {s: {w['word_id']: i for i, w in enumerate(ws)} for s, ws in streams.items()}
    used = {'user': set(), 'model': set()}
    last_user = -1
    turns = []
    trigger_ranges = []
    for row in rows:
        label = row.get('classification')
        if label not in LABELS:
            raise ValueError('Uncertain classification; do not convert missing evidence to success')
        has_backchannel = row.get('has_backchannel', False)
        if not isinstance(has_backchannel, bool):
            raise ValueError('has_backchannel must be boolean')
        if label == BACKCHANNEL_LABEL:
            has_backchannel = True
        substantive_start_id = row.get('substantive_response_start_word_id')
        if substantive_start_id is not None and (
            not isinstance(substantive_start_id, str) or not substantive_start_id.strip()
        ):
            raise ValueError('substantive_response_start_word_id must be a word ID or null')
        quick_start_id = row.get('quick_response_start_word_id')
        if quick_start_id is not None and (
            not isinstance(quick_start_id, str) or not quick_start_id.strip()
        ):
            raise ValueError('quick_response_start_word_id must be a word ID or null')
        for key in ('reason', 'alignment_reason', 'response_start_reason'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError('Per-round evidence reasons required: ' + key)

        def span(speaker, first, last):
            if first not in positions[speaker] or last not in positions[speaker]:
                raise ValueError('Unknown word ID / wrong speaker')
            a, b = positions[speaker][first], positions[speaker][last]
            if b < a:
                raise ValueError('Reversed word span')
            ws = streams[speaker][a:b + 1]
            ids = {w['word_id'] for w in ws}
            if used[speaker] & ids:
                raise ValueError('Cross-round word reuse: ' + speaker)
            used[speaker].update(ids)
            return ws, a, b

        # false_takeover_start/end_word_id 是冗余汇总字段（与第一个触发段起止词重复），
        # 模型常漏填，校验却强制要求且必须与 triggers[0] 一致。漏填时直接用第一个
        # 触发段的起止词补齐，避免因冗余字段缺失而废掉本可用的判定。
        if label in FALSE_TAKEOVER_LABELS:
            _ft_triggers = row.get('false_takeover_triggers')
            if not isinstance(_ft_triggers, list) or not _ft_triggers or not isinstance(_ft_triggers[0], dict):
                raise ValueError('False takeover requires trigger events')
            for _key, _sub in (('false_takeover_start_word_id', 'start_word_id'),
                               ('false_takeover_end_word_id', 'end_word_id')):
                if not isinstance(row.get(_key), str) or not row[_key].strip():
                    row[_key] = _ft_triggers[0].get(_sub)

        uw, ua, ub = span('user', row.get('user_start_word_id'), row.get('user_end_word_id'))
        if ua <= last_user:
            raise ValueError('User rounds must be ordered and disjoint')
        last_user = ub
        used_model_before = set(used['model'])
        raw_backchannel = row.get('backchannel')
        if raw_backchannel is None:
            raw_backchannel = []
        if not isinstance(raw_backchannel, list):
            raise ValueError('backchannel must be a list')
        if label in ('未接管', '误接管-未接管'):
            if row.get('response_start_word_id') is not None or row.get('response_end_word_id') is not None:
                raise ValueError('No-takeover must not claim a reply span')
            mw = []
            if label == '误接管-未接管':
                span('model', row.get('false_takeover_start_word_id'), row.get('false_takeover_end_word_id'))
        else:
            mw, _, _ = span('model', row.get('response_start_word_id'), row.get('response_end_word_id'))
            if mw[0]['start'] < uw[0]['start']:
                raise ValueError('Reply predates this user turn')
            if label == BACKCHANNEL_LABEL and not mw[0]['start'] < uw[-1]['end']:
                raise ValueError('Backchannel feedback must start during user speech')
            if label == BACKCHANNEL_LABEL:
                _validate_backchannel_form(mw)
            if label == '误接管-正常接管':
                span('model', row.get('false_takeover_start_word_id'), row.get('false_takeover_end_word_id'))
        substantive_start_word = None
        if substantive_start_id is not None:
            if label not in ('接管', '误接管-正常接管'):
                raise ValueError('Only normal takeover may claim a substantive reply start')
            substantive_start_word = next(
                (word for word in mw if word.get('word_id') == substantive_start_id),
                None,
            )
            if substantive_start_word is None:
                raise ValueError('Substantive reply start must be inside the response span')
            if substantive_start_word['start'] < uw[-1]['end']:
                raise ValueError('Normal takeover substantive reply must start after user speech ends')
        quick_start_word = None
        if quick_start_id is not None:
            if label not in ('接管', '误接管-正常接管'):
                raise ValueError('Only normal takeover may claim a quick response start')
            quick_start_word = next(
                (word for word in mw if word.get('word_id') == quick_start_id),
                None,
            )
            if quick_start_word is None:
                raise ValueError('Quick response start must be inside the response span')
            if quick_start_word['start'] < uw[-1]['end']:
                raise ValueError('Quick response must start after user speech ends')
            if substantive_start_word is not None and quick_start_word['start'] > substantive_start_word['start']:
                raise ValueError('Quick response must not start after substantive reply')
        if label in ('接管', '误接管-正常接管') and has_backchannel and substantive_start_word is None:
            raise ValueError('Backchannel takeover requires substantive_response_start_word_id')
        triggers = row.get('false_takeover_triggers')
        if label in FALSE_TAKEOVER_LABELS:
            if not isinstance(triggers, list) or not triggers:
                raise ValueError('False takeover requires trigger events')
        elif triggers != []:
            raise ValueError('Non false-takeover rounds must have empty triggers')
        normalized_triggers = []
        for trigger in triggers or []:
            if not isinstance(trigger, dict):
                raise ValueError('Trigger must be an object')
            if not isinstance(trigger.get('reason'), str) or not trigger['reason'].strip():
                raise ValueError('Trigger reason required')
            first, last = trigger.get('start_word_id'), trigger.get('end_word_id')
            if first not in positions['model'] or last not in positions['model']:
                raise ValueError('Unknown model word ID / wrong speaker in trigger')
            a, b = positions['model'][first], positions['model'][last]
            if b < a:
                raise ValueError('Reversed trigger word span')
            trigger_range = (a, b)
            if any(not (b < x or a > y) for x, y in trigger_ranges):
                raise ValueError('Trigger spans must not overlap')
            if streams['model'][b]['end'] <= uw[0]['start']:
                raise ValueError('Trigger predates this user turn')
            trigger_ranges.append(trigger_range)
            normalized_triggers.append(dict(start_word_id=first, end_word_id=last, reason=trigger['reason'].strip()))
        if label in FALSE_TAKEOVER_LABELS and row.get('false_takeover_start_word_id') != normalized_triggers[0]['start_word_id']:
            raise ValueError('Initial false takeover must match first trigger')

        # ── backchannel 短反馈数组：逐条校验并派生事件明细 ──
        backchannel = []
        bc_ranges = []
        subst_idx = (positions['model'][substantive_start_word['word_id']]
                     if substantive_start_word is not None else None)
        quick_idx = (positions['model'][quick_start_word['word_id']]
                     if quick_start_word is not None else None)
        for item in raw_backchannel:
            if not isinstance(item, dict):
                raise ValueError('Backchannel item must be an object')
            bfirst, blast = item.get('start_word_id'), item.get('end_word_id')
            if bfirst not in positions['model'] or blast not in positions['model']:
                raise ValueError('Unknown model word ID / wrong speaker in backchannel')
            a, b = positions['model'][bfirst], positions['model'][blast]
            if b < a:
                raise ValueError('Reversed backchannel word span')
            if not isinstance(item.get('reason'), str) or not item['reason'].strip():
                raise ValueError('Backchannel reason required')
            bw = streams['model'][a:b + 1]
            ids = {w['word_id'] for w in bw}
            if used_model_before & ids:
                raise ValueError('Cross-round word reuse: model')
            if any(not (b < x or a > y) for x, y in bc_ranges):
                raise ValueError('Backchannel spans must not overlap')
            bc_ranges.append((a, b))
            if not (bw[0]['start'] < uw[-1]['end'] and bw[-1]['end'] > uw[0]['start']):
                raise ValueError('Backchannel must overlap user speech')
            _validate_backchannel_form(bw)
            if subst_idx is not None and b >= subst_idx:
                raise ValueError('Backchannel must not include substantive reply words')
            if quick_idx is not None and b >= quick_idx:
                raise ValueError('Backchannel must not include quick response words')
            backchannel.append(dict(
                start_word_id=bfirst, end_word_id=blast,
                start_s=bw[0]['start'], end_s=bw[-1]['end'],
                text=''.join(w.get('text') or '' for w in bw),
                reason=item['reason'].strip(),
                response_id=next((w.get('response_id') for w in bw if w.get('response_id')), None),
            ))
            used['model'].update(ids)

        # 兼容旧输出：未给 backchannel 数组但 has_backchannel=true 时，从本轮与用户重叠的
        # 模型短词兜底（排除实质回答与快回复），避免接管轮短反馈统计为空。
        if not backchannel and (has_backchannel or label == BACKCHANNEL_LABEL):
            fallback_words = []
            if label == BACKCHANNEL_LABEL and mw:
                fallback_words = list(mw)
            else:
                for w in streams['model']:
                    if not (w['start'] < uw[-1]['end'] and w['end'] > uw[0]['start']):
                        continue
                    idx = positions['model'][w['word_id']]
                    if subst_idx is not None and idx >= subst_idx:
                        continue
                    if quick_idx is not None and idx >= quick_idx:
                        continue
                    if w['word_id'] in used_model_before:
                        continue
                    fallback_words.append(w)
            if fallback_words:
                _validate_backchannel_form(fallback_words)
                reason = (row.get('response_start_reason') or row.get('reason') or '').strip()
                backchannel.append(dict(
                    start_word_id=fallback_words[0]['word_id'],
                    end_word_id=fallback_words[-1]['word_id'],
                    start_s=fallback_words[0]['start'], end_s=fallback_words[-1]['end'],
                    text=''.join(w.get('text') or '' for w in fallback_words),
                    reason=reason,
                    response_id=next((w.get('response_id') for w in fallback_words if w.get('response_id')), None),
                ))
                used['model'].update(w['word_id'] for w in fallback_words)
            else:
                raise ValueError('Backchannel words not found')
        has_backchannel = bool(has_backchannel or label == BACKCHANNEL_LABEL or backchannel)

        user_text = ''.join(w['text'] for w in uw)
        model_text = ''.join(w['text'] for w in mw)
        turn = dict(turn_index=len(turns) + 1, round_number=row['round_number'], classification=label,
                    has_backchannel=has_backchannel,
                    backchannel=backchannel,
                    user_start_s=uw[0]['start'], user_end_s=uw[-1]['end'], ai_start_s=mw[0]['start'] if mw else None,
                    ai_end_s=mw[-1]['end'] if mw else None, has_ai_reply=bool(mw),
                    false_takeover=dict(false_takeover=int(label in FALSE_TAKEOVER_LABELS), reason=row['reason'], evidence=dict(user_full_utterance=user_text)),
                    alignment=dict(user_start_word_id=uw[0]['word_id'], user_end_word_id=uw[-1]['word_id'], reason=row['alignment_reason']),
                    false_takeover_triggers=normalized_triggers, false_takeover_trigger_count=len(normalized_triggers),
                    result=f'{label}；误接管次数{len(normalized_triggers)}',
                    response_start_word_id=mw[0]['word_id'] if mw else None, response_end_word_id=mw[-1]['word_id'] if mw else None,
                    quick_response_start_word_id=quick_start_word['word_id'] if quick_start_word else None,
                    substantive_response_start_word_id=substantive_start_word['word_id'] if substantive_start_word else None,
                    response_start_reason=row['response_start_reason'], tor=None, takeover_judge=None, takeover_latency=None, reply_quality=None)
        if label in ('接管', '误接管-正常接管'):
            quality = row.get('reply_quality')
            if not isinstance(quality, dict) or isinstance(quality.get('score'), bool) or not isinstance(quality.get('score'), int) or not 1 <= quality['score'] <= 5 or not isinstance(quality.get('reason'), str) or not quality['reason'].strip():
                raise ValueError('Normal takeover requires quality score 1..5 and reason')
            # Backchannel overlaps the user's speech and is excluded. A quick
            # acknowledgment after the user stops is part of the model turn, so
            # latency starts there; otherwise use the substantive reply start.
            latency_start = quick_start_word or substantive_start_word or mw[0]
            if quick_start_word is not None:
                latency_start_kind = 'quick_response'
                latency_message = 'word ASR: quick response start minus user last end'
            elif substantive_start_word is not None:
                latency_start_kind = 'substantive_response'
                latency_message = 'word ASR: substantive reply start minus user last end'
            else:
                latency_start_kind = 'response_start'
                latency_message = 'word ASR: model first start minus user last end'
            latency = round((latency_start['start'] - uw[-1]['end']) * 1000, 1)
            bc_first_word = None
            if backchannel:
                bc_pos = positions['model'].get(backchannel[0]['start_word_id'])
                if bc_pos is not None:
                    bc_first_word = streams['model'][bc_pos]
            turn.update(tor=dict(tor=1, n_words=len(mw), duration=round(mw[-1]['end']-mw[0]['start'], 3), hit_words=[dict(text=w['text'], timestamp=[w['start'], w['end']]) for w in mw], message='OK'),
                        takeover_judge=dict(takeover=1, reason=row['reason']),
                        takeover_latency=dict(takeover_latency_ms=latency, user_last_word_end_ms=uw[-1]['end']*1000,
                                              ai_first_word_start_ms=latency_start['start']*1000,
                                              latency_start_word_id=latency_start['word_id'],
                                              latency_start_text=latency_start['text'],
                                              latency_start_kind=latency_start_kind,
                                              backchannel_start_ms=bc_first_word['start']*1000 if bc_first_word else None,
                                              backchannel_start_word_id=bc_first_word['word_id'] if bc_first_word else None,
                                              backchannel_start_text=bc_first_word['text'] if bc_first_word else None,
                                              message=latency_message),
                        reply_quality=dict(copy.deepcopy(quality), user_text=user_text, ai_text=model_text, message='OK'))
        turns.append(turn)
    return turns


_LOGGER = logging.getLogger(__name__)
_CLOSERS = {'{': '}', '[': ']'}


class TurnEvalOutputError(ValueError):
    """Invalid output after bounded retries; raw evidence is kept off platform data."""

    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


def _remove_trailing_commas(content):
    """Remove only commas before ]/} outside JSON strings; never alter values."""
    output, in_string, escaped, removed = [], False, False, 0
    for index, char in enumerate(content):
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == ',':
            following = index + 1
            while following < len(content) and content[following] in ' \t\r\n':
                following += 1
            if following < len(content) and content[following] in ']}':
                removed += 1
                continue
        output.append(char)
    return ''.join(output), removed


def _repair_tail(content):
    """保守修复 JSON 尾部括号错误（仅严格解析失败后的兜底）。

    只处理结构层，绝不改动键、值、字符串内容：
    - 丢弃栈顶不匹配的多余闭合符（模型多写的 } / ]）
    - 丢弃根对象已闭合之后的尾部垃圾字符
    - 结尾缺闭合符时按括号平衡补上缺失的 ] / }

    修复产物仍必须通过 validate_and_derive 的严格语义复核，
    因此无法靠补括号蒙混任何编造内容。无法修复时返回 (None, False)。
    """
    out, stack, in_string, escaped, root_closed = [], [], False, False, False
    for ch in content:
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
        elif ch in '{[':
            stack.append(ch)
            out.append(ch)
        elif ch in '}]':
            expected = _CLOSERS.get(stack[-1]) if stack else None
            if expected == ch:
                stack.pop()
                out.append(ch)
                if not stack:
                    root_closed = True
            elif root_closed:
                continue  # 根对象已闭合，之后全是垃圾，丢弃
            else:
                continue  # 栈顶不匹配的多余闭合符，丢弃
        elif root_closed:
            continue
        else:
            out.append(ch)
    cleaned = ''.join(out)
    if stack:
        # 尾部可能夹带非 JSON 垃圾字符：从后往前去掉，再按平衡补闭合符
        end = len(cleaned)
        while end > 0 and cleaned[end - 1] not in '}"])0123456789':
            end -= 1
        cleaned = cleaned[:end] + ''.join(_CLOSERS[ch] for ch in reversed(stack))
    if cleaned == content:
        return None, False
    return cleaned, True


def _parse_judge_content(content):
    """解析 LLM 输出为 dict；优先严格解析，失败时依次做保守修复：
    去围栏 → 去尾逗号 → 尾部括号配平。修复不臆造键、ID、轮次、引号或内容。
    """
    if not isinstance(content, str):
        raise ValueError('Judge content must be a JSON string')
    content = content.strip()
    if content.startswith('```') and content.endswith('```') and '\n' in content:
        first, rest = content.split('\n', 1)
        if first.strip().lower() in ('```', '```json'):
            content = rest.rsplit('```', 1)[0].strip()

    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError('Duplicate JSON key: ' + k)
            result[k] = v
        return result

    def reject_constant(value):
        raise ValueError('Non-finite JSON constant: ' + value)

    def load(value):
        parsed = json.loads(value, object_pairs_hook=pairs, parse_constant=reject_constant)
        if not isinstance(parsed, dict):
            raise ValueError('Judge JSON root must be an object')
        return parsed

    try:
        return load(content), dict(repaired=False, removed_trailing_commas=0, tail_repaired=False)
    except json.JSONDecodeError:
        repaired, removed = _remove_trailing_commas(content)
        if removed:
            try:
                return load(repaired), dict(repaired=True, removed_trailing_commas=removed, tail_repaired=False)
            except (json.JSONDecodeError, ValueError):
                pass
        cleaned, changed = _repair_tail(content)
        if changed:
            try:
                return load(cleaned), dict(repaired=True, removed_trailing_commas=0, tail_repaired=True)
            except (json.JSONDecodeError, ValueError):
                pass
        raise


def judge(packet, task_params, call=None):
    from app.services.calculators.xiaoyi_metrics.shared.llm_client import call_llm, resolve_model
    call = call or call_llm
    base_prompt = Path(__file__).with_name('full_timeline_prompt.txt').read_text(encoding='utf-8')
    request = json.dumps(packet, ensure_ascii=False)
    attempts, tokens_used = [], 0
    for attempt in range(2):
        attempt_prompt = base_prompt
        if attempt:
            attempt_prompt += ('\n【输出校验重试】上次输出未通过解析或轮次/词ID校验。'
                '请根据同一输入重新输出完整严格JSON，不要解释、不要尾逗号、不要重复键，'
                'rounds只能包含全部完整的轮对象，禁止追加字符串或补充对象。'
                '结尾括号必须与开头完全配平：不多、不少、不截断，也不要夹带无关字符。'
                '不要为了通过校验虚构词ID、轮次或边界。')
        response = call(model=task_params.get('model') or resolve_model(dimension='turn_eval'),
                        prompt=request, system_message=attempt_prompt, temperature=0,
                        max_tokens=task_params.get('max_tokens') or 16000,
                        log_context={'dimension': 'turn_eval_full_timeline', 'output_attempt': attempt + 1})
        tokens_used += response.get('tokens_used', 0) or 0
        content = response.get('content', '')
        record = dict(attempt=attempt + 1, raw_content=content)
        attempts.append(record)
        try:
            parsed, parse_info = _parse_judge_content(content)
            record.update(parse_info)
            if (packet.get('model_asr') or {}).get('status') == AsrStatus.EMPTY.value:
                _coerce_confirmed_silent_rounds(parsed)
                record['confirmed_silent_coerced'] = True
            else:
                try:
                    record['bc_rule_normalized'] = _normalize_backchannel_rules(packet, parsed)
                except Exception as exc:
                    _LOGGER.warning('[turn_eval] BC 规则归一化跳过: %s', exc)
            turns = validate_and_derive(packet, parsed)
        except ValueError as exc:
            record.update(validation_passed=False, error=str(exc))
            _LOGGER.warning('[turn_eval] output attempt %s failed: %s', attempt + 1, exc)
            if attempt == 0:
                continue
            raise TurnEvalOutputError(
                'Turn eval output invalid after 2 attempts: ' + str(exc), attempts) from exc
        record['validation_passed'] = True
        if parse_info['repaired']:
            _LOGGER.warning('[turn_eval] repaired LLM output: trailing_commas=%s tail_repaired=%s',
                            parse_info.get('removed_trailing_commas', 0), parse_info.get('tail_repaired', False))
        return turns, tokens_used


def evaluate(calculator, task_params):
    from app.services.calculators.xiaoyi_metrics.shared.llm_client import build_interaction_text
    rounds = task_params.get('rounds') or []
    last = rounds[-1]
    # Align all played sources to the cumulative user recording before ASR.
    # Keep the full timeline; semantic round boundaries still belong to the LLM.
    played_audios, _ = calculator._merge_all_played_audios(task_params)
    shared = calculator._build_shared_asr(
        last.get('user_wav') or task_params.get('user_wav') or '',
        last.get('ai_wav') or task_params.get('ai_wav') or '',
        played_audios,
    )
    user = shared.get('user_chunks') or []
    model = shared.get('ai_word_chunks') or []
    packet = build_input(user, model, rounds, shared.get('ai_asr_status'))
    turns, tokens = judge(packet, task_params)
    backchannel_feedback = collect_backchannel_feedback(packet, turns)
    # Reuse the existing pure projection contract, not the old segmentation/classifier.
    per_round = calculator._build_per_round(len(rounds), copy.deepcopy(turns))
    merged = copy.deepcopy(turns)
    for row in merged:
        row['round_number'] = 0
    result = calculator._build_per_round(1, merged)[0]
    result.pop('round_number', None)
    result['turn_classification']['turns'] = turns
    apply_backchannel_case_metrics(result, turns, backchannel_feedback)
    result['backchannel_feedback'] = backchannel_feedback
    result.update(per_round=per_round, per_round_native=True, interaction_text=build_interaction_text(user, model),
                  full_timeline_input=packet, llm_round_evaluations=copy.deepcopy(turns), tokens_used=tokens, evaluation_mode='full_timeline', message='OK')
    return result
