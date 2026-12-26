import json
import pytest
from app.services.calculators.xiaoyi_metrics.env_judge import env_judge as m
from app.services.calculators.xiaoyi_metrics.env_judge.strategy import EnvJudgeCalculator


def chunks(words):
    return [{'text': t, 'timestamp': [s, e]} for t, s, e in words]


@pytest.fixture
def setup(monkeypatch):
    calls = []
    monkeypatch.setattr(m.os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(m, 'exists', lambda p: True)
    monkeypatch.setattr(m, 'get_llm_config', lambda: {})
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (
        chunks([('刚才是什么声音', 10.0, 11.2), ('怎么啦', 4.5, 4.9), ('我刚才的回答', 2.0, 3.0)][:1]) if p == 'user.wav'
        else chunks([('怎么啦', 4.5, 4.9), ('嗯', 5.3, 5.7), ('我这边没有听到声音哦', 12.0, 13.0), ('可能您那边环境音', 13.2, 14.0)]),
        'ok'))
    monkeypatch.setattr(m, 'resolve_model', lambda dimension='': 'offline-test')

    def judge(**kw):
        calls.append(kw)
        return {'content': json.dumps({'understand_correct': True, 'score': 4, 'reason': '基本一致'}),
                'tokens_used': 100, 'input_token': 80, 'output_token': 20}

    monkeypatch.setattr(m, 'call_llm_api', judge)
    return calls


def run(**kw):
    args = dict(ai_wav='ai.wav', user_wav='user.wav', correctAnswer='连续键盘敲击',
                model='offline-test', env_type=False, input_audio_done_ms=11200.0)
    args.update(kw)
    return m.evaluate_env_judge(**args)


def test_only_round2_content_sent_to_text_llm(setup):
    events = [
        {'type': 'response.audio_transcript.delta', 't_ms': 4600.0, 'round': 1},
        {'type': 'response.audio_transcript.delta', 't_ms': 5400.0, 'round': 1},
        {'type': 'response.audio_transcript.delta', 't_ms': 12200.0, 'round': 2},
        {'type': 'response.audio_transcript.delta', 't_ms': 12600.0, 'round': 2},
    ]
    r = run(events=events)
    assert len(setup) == 1
    kw = setup[0]
    prompt = kw['prompt']
    # 仅取第二轮：用户询问为“刚才是什么声音”，模型回复为问句之后的词
    assert r['query_asr'] == '刚才是什么声音'
    assert r['ai_answer'] == '我这边没有听到声音哦可能您那边环境音'
    assert r['user_question_start_ms'] == 10000.0
    assert r['user_question_end_ms'] == 11200.0
    assert r['model_first_word_start_ms'] == 12000.0
    assert r['response_latency_ms'] == 800.0
    # 文本裁判：不传音频，prompt 含第二轮时间线且不含第一轮模型回复
    assert 'file_paths' not in kw
    assert 'full_word_timeline' in prompt or '"word_id"' in prompt
    assert '"speaker": "model"' in prompt
    assert '我这边没有听到声音哦' in prompt
    assert '怎么啦' not in prompt and '"嗯"' not in prompt
    assert r['understand_correct'] is True and r['score'] == 4
    # 文本时延 = 首字 delta 12200 − 输入音频完成 11200
    assert r['char_return_ms'] == 12200.0
    assert r['input_audio_done_ms'] == 11200.0
    assert r['text_latency_ms'] == 1000.0
    assert r['text_latency_mapping'] == 'first_delta'


def test_text_llm_uses_r2_only_when_r1_semantic_speech_and_reply(setup, monkeypatch):
    # 模拟有语义环境：r1 环境音播报 + r1 模型回复，r2 才提问与正式回复
    def asr(path):
        if path == 'user.wav':
            return chunks([
                ('刚才广播说的是航站楼通知', 1.0, 4.0),   # r1 环境音播报
                ('刚才广播说什么', 20.0, 21.0),           # r2 用户询问
            ]), 'ok'
        return chunks([
            ('收到', 5.0, 5.4),                       # r1 模型回复
            ('刚才广播说的是航班二七九四', 22.0, 24.0),  # r2 模型回复
        ]), 'ok'
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', asr)
    r = run(correctAnswer='航班2794', env_type=1)
    prompt = setup[0]['prompt']
    assert r['query_asr'] == '刚才广播说什么'
    assert r['ai_answer'] == '刚才广播说的是航班二七九四'
    assert r['response_latency_ms'] == 1000.0  # 22.0 - 21.0
    assert '航站楼通知' not in prompt and '收到' not in prompt
    assert '刚才广播说什么' in prompt and '航班二七九四' in prompt


def test_negative_audio_latency_does_not_block_scoring(setup, monkeypatch):
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (
        chunks([('刚才是什么声音', 10.0, 11.0)]) if p == 'user.wav'
        else chunks([('我这边没听到', 10.5, 11.5)]), 'ok'))
    r = run()
    assert len(setup) == 1
    assert r['response_latency_ms'] is None
    assert r['raw_response_latency_ms'] == -500.0
    assert r['understand_correct'] is True and r['score'] == 4


def test_text_latency_negative_excluded_but_scoring_kept(setup):
    events = [{'type': 'response.audio_transcript.delta', 't_ms': 11000.0, 'round': 2}]
    r = run(events=events, input_audio_done_ms=11200.0)
    assert r['raw_text_latency_ms'] == -200.0
    assert r['text_latency_ms'] is None
    assert '负值' in r['text_latency_reason']
    assert r['score'] == 4


def test_missing_events_text_latency_none(setup):
    r = run(events=None)
    assert r['response_latency_ms'] == 800.0
    assert r['text_latency_ms'] is None
    assert '未提供' in r['text_latency_reason']
    assert r['score'] == 4


def test_llm_transport_failure_keeps_audio_latency(setup, monkeypatch):
    def judge(**kw):
        raise RuntimeError('offline failure')
    monkeypatch.setattr(m, 'call_llm_api', judge)
    r = run()
    assert r['response_latency_ms'] == 800.0
    assert r['is_success'] is False and r['understand_correct'] is None
    assert 'LLM 调用失败' in r['message']


def test_llm_invalid_json(setup, monkeypatch):
    monkeypatch.setattr(m, 'call_llm_api', lambda **kw: {'content': 'invalid JSON'})
    r = run()
    assert r['response_latency_ms'] == 800.0
    assert r['understand_correct'] is None
    assert '解析失败' in r['message']


def test_asr_failure_is_evaluation_exception(setup, monkeypatch):
    def broken(*args):
        raise RuntimeError('ASR unavailable')
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', broken)
    r = run()
    assert not setup
    assert r['excluded_from_statistics'] is True and r['understand_correct'] is None


@pytest.mark.parametrize('side', ['user.wav', 'ai.wav'])
def test_empty_asr_is_exception_not_business_failure(setup, monkeypatch, side):
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (
        (chunks([]) if p == side else chunks([('刚才是什么声音', 1.0, 2.0)]) if p == 'user.wav'
         else chunks([('回答', 3.0, 4.0)])), 'silent'))
    r = run()
    assert not setup
    assert r['excluded_from_statistics'] is True
    assert r['understand_correct'] is None and r['score'] is None


def test_navigation_and_earlier_reply_not_belong_to_question(monkeypatch):
    user = chunks([('靠右侧行驶往苏州南通方向', 4.73, 10.315),
                   ('刚刚说了什么内容', 37.64, 39.075)])
    model = chunks([('听起来你正在高速路上导航', 12.35, 20.0),
                    ('刚刚是提示你先靠右侧行驶', 40.31, 47.375)])
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (user if p == 'user' else model, 'ok'))
    r = m._calculate_response_latency(None, 'user', 'model')
    assert r['user_question_text'] == '刚刚说了什么内容'
    assert r['user_question_start_ms'] == 37640.0
    assert r['user_question_end_ms'] == 39075.0
    assert r['model_first_word_start_ms'] == 40310.0
    assert r['response_latency_ms'] == 1235.0


def test_early_reply_reported_negative(monkeypatch):
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (
        chunks([('问', 2.0, 3.0)]) if p == 'user' else chunks([('答', 2.5, 2.8), ('尾', 4.0, 5.0)]), 'ok'))
    r = m._calculate_response_latency(None, 'user', 'model')
    assert r['raw_response_latency_ms'] == -500.0
    assert r['response_latency_ms'] is None


def test_mixed_single_chunk_does_not_fabricate_question_start(monkeypatch):
    monkeypatch.setattr(m, 'get_asr_chunks_with_status', lambda p: (
        chunks([('导航播报刚才说了什么内容', 4.0, 9.0)]) if p == 'user'
        else chunks([('回答', 10.0, 11.0)]), 'ok'))
    r = m._calculate_response_latency(None, 'user', 'model')
    assert r['response_latency_ms'] is None
    assert '同一ASR片段' in r['message']


def test_prompt_is_text_only_and_requires_core_semantics():
    for script_type in ('semantic', 'non_semantic'):
        p = m.build_env_judge_prompt('参考内容', script_type,
                                     timeline=[{'word_id': 'M00000', 'speaker': 'model', 'text': '回答', 'start': 1.0, 'end': 1.2}])
        assert '音频为主要依据' not in p
        assert '不能因ASR为空' not in p
        assert 'full_word_timeline' in p or 'speaker=model' in p
        assert '参考内容' in p
        assert 'understand_correct' in p


def test_strategy_per_round_skips_round1_and_evaluates_round2(monkeypatch):
    calls = []

    def fake_run(task_params):
        calls.append(task_params)
        return {'enabled': True, 'understand_correct': True, 'understand_correct_pass': 1,
                'score': 4, 'reason': 'ok', 'response_latency_ms': 900.0,
                'text_latency_ms': 800.0, 'user_wav': task_params.get('user_wav')}

    calc = EnvJudgeCalculator()
    monkeypatch.setattr(calc, 'run', fake_run)
    task_params = {
        'rounds': [
            {'round': 0, 'user_wav': 'r1_user.wav', 'ai_wav': 'r1_ai.wav'},
            {'round': 1, 'user_wav': 'r2_user.wav', 'ai_wav': 'r2_ai.wav', 'correctAnswer': '答案'},
        ],
        'correctAnswer': '答案', 'env_type': 0,
    }
    rows = calc._calculate_per_round(task_params)
    assert len(rows) == 2
    assert rows[0]['skipped'] is True and '跳过' in rows[0]['message']
    assert rows[1]['understand_correct'] is True and rows[1]['round_number'] == 1
    assert len(calls) == 1
    assert calls[0]['user_wav'] == 'r2_user.wav' and calls[0]['ai_wav'] == 'r2_ai.wav'
    assert calc._agg_result['score'] == 4
    assert 'round_number' not in calc._agg_result
