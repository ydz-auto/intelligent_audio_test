"""VOICE_LLM 说话人时间轴：STM/RTTM 文本与 user/ai 双轨段生成。

覆盖三条产出链路：
- 共享文本工具（shared.utils.timeline_text）；
- E2E 驱动（小艺 livechat v1 双轨 PCM / v2 整段录屏）→ stm_hyp / rttm_hyp；
- API realtime 会话 timeline（毫秒）→ user/ai 段（秒）。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from api_test_service.core.realtime_session_executor import RealtimeSessionExecutor
from device_service.infrastructure.drivers.harmony.xiaoyi_livechat.v1 import Xiaoyilivechat
from device_service.infrastructure.drivers.harmony.xiaoyi_livechat.v2 import XiaoyilivechatV2
from shared.utils.timeline_text import (
    build_timeline_text,
    segments_to_rttm,
    segments_to_stm,
)


class TestTimelineText:
    def test_stm_and_rttm_format(self):
        segments = [
            {'speaker': 'user', 'start': 0.0, 'end': 2.5, 'text': '你好'},
            {'speaker': 'ai', 'start': 2.5, 'end': 4.0, 'text': '你好呀'},
        ]
        stm = segments_to_stm(segments, file_name='livechat')
        rttm = segments_to_rttm(segments, file_name='livechat')
        assert stm.splitlines() == [
            'livechat 1 user 0.000 2.500 你好',
            'livechat 1 ai 2.500 4.000 你好呀',
        ]
        assert rttm.splitlines() == [
            'SPEAKER livechat 1 0.000 2.500 <NA> <NA> user <NA> 你好',
            'SPEAKER livechat 1 2.500 1.500 <NA> <NA> ai <NA> 你好呀',
        ]

    def test_invalid_segments_dropped_and_sorted(self):
        segments = [
            {'speaker': 'ai', 'start': 3.0, 'end': 4.0},
            {'speaker': '', 'start': 0.0, 'end': 1.0},
            {'speaker': 'user', 'start': 2.0, 'end': 2.0},
            {'speaker': 'user', 'start': 1.0, 'end': 2.0},
            None,
        ]
        assert segments_to_stm(segments).splitlines() == ['session 1 user 1.000 2.000',
                                                          'session 1 ai 3.000 4.000']

    def test_empty_segments_yield_empty_text(self):
        assert build_timeline_text([]) == {'stm_hyp': '', 'rttm_hyp': ''}


def _driver_without_init(driver_cls):
    """绕过驱动初始化（依赖设备连接），只测时间轴字段生成。"""
    return object.__new__(driver_cls)


class TestXiaoyiLiveChatV1Timeline:
    def test_user_and_ai_segments(self):
        driver = _driver_without_init(Xiaoyilivechat)
        driver.question_text = '打开空调'
        driver.answer_text = '好的'
        driver._ai_first_frame_ms = 1_000_500
        driver._ai_wav_duration_s = 2.0
        fields = driver._voice_timeline_fields({'start_ms': 1_000_000, 'end_ms': 1_002_000})
        assert fields['stm_hyp'].splitlines() == [
            'livechat 1 user 0.000 2.000 打开空调',
            'livechat 1 ai 0.500 2.500 好的',
        ]
        assert 'SPEAKER livechat 1 0.500 2.000 <NA> <NA> ai' in fields['rttm_hyp']

    def test_missing_ai_audio_keeps_user_segment_only(self):
        driver = _driver_without_init(Xiaoyilivechat)
        driver._ai_first_frame_ms = None
        driver._ai_wav_duration_s = 0.0
        fields = driver._voice_timeline_fields({'start_ms': 1_000_000, 'end_ms': 1_001_000})
        assert fields['stm_hyp'].splitlines() == ['livechat 1 user 0.000 1.000']

    def test_missing_playback_window_yields_empty(self):
        driver = _driver_without_init(Xiaoyilivechat)
        assert driver._voice_timeline_fields({}) == {'stm_hyp': '', 'rttm_hyp': ''}


class TestXiaoyiLiveChatV2Timeline:
    def test_split_by_ai_first_frame(self):
        driver = _driver_without_init(XiaoyilivechatV2)
        driver.question_text = '放首歌'
        driver.answer_text = '好的'
        driver._recorder_first_frame_ms = 1_003_000
        fields = driver._voice_timeline_fields(
            {'start_ms': 1_000_000, 'end_ms': 1_005_000}, wav_duration=6.0)
        assert fields['stm_hyp'].splitlines() == [
            'livechat 1 user 0.000 3.000 放首歌',
            'livechat 1 ai 3.000 6.000 好的',
        ]

    def test_without_first_frame_falls_back_to_playback_window(self):
        driver = _driver_without_init(XiaoyilivechatV2)
        driver._recorder_first_frame_ms = None
        fields = driver._voice_timeline_fields(
            {'start_ms': 1_000_000, 'end_ms': 1_002_000}, wav_duration=0.0)
        assert fields['stm_hyp'].splitlines() == ['livechat 1 user 0.000 2.000']


class TestRealtimeSessionTimelineSegments:
    def test_rounds_to_user_ai_segments(self):
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1500,
             'ai_start_ms': 1800, 'ai_end_ms': 4000},
            {'round_number': 2, 'input_start_ms': 5000, 'input_end_ms': 6200,
             'ai_start_ms': 6500, 'ai_end_ms': 8000},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        assert [(s['speaker'], s['start'], s['end']) for s in segments] == [
            ('user', 0.0, 1.5), ('ai', 1.8, 4.0),
            ('user', 5.0, 6.2), ('ai', 6.5, 8.0),
        ]
        stm = build_timeline_text(segments)['stm_hyp']
        assert stm.splitlines()[0] == 'session 1 user 0.000 1.500'

    def test_incomplete_round_skipped(self):
        assert RealtimeSessionExecutor._timeline_segments(
            {'rounds': [{'input_start_ms': 0}, {'ai_start_ms': 100, 'ai_end_ms': 100}]}
        ) == []

    def test_ai_segments_ms_splits_segments_by_pause(self):
        """AI 真实语音片段（带停顿切分）按段输出，不压成一条连续 AI 段。"""
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1500,
             'ai_start_ms': 1800, 'ai_end_ms': 5000,
             'ai_segments_ms': [[1800, 2600], [3000, 4200]]},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        assert [(s['speaker'], s['start'], s['end']) for s in segments] == [
            ('user', 0.0, 1.5),
            ('ai', 1.8, 2.6),
            ('ai', 3.0, 4.2),
        ]

    def test_old_timeline_without_bursts_falls_back_to_ai_window(self):
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1000,
             'ai_start_ms': 1500, 'ai_end_ms': 3000, 'ai_segments_ms': []},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        assert [(s['speaker'], s['start'], s['end']) for s in segments] == [
            ('user', 0.0, 1.0),
            ('ai', 1.5, 3.0),
        ]

    def test_ai_segments_carry_reply_text(self):
        """API 结果回复文本写入 AI 段 → STM/RTTM 文本列可供 hover 展示。"""
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1000,
             'ai_start_ms': 1500, 'ai_end_ms': 3000,
             'ai_segments_ms': [[1500, 2000], [2400, 3000]],
             'question_text': '用户问题', 'reply_text': '第一行\n第二行 回复'},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        # 同一回复的多个语音片段按片段时长比例拆分文本，不再每段重复整段全文
        assert [s['text'] for s in segments] == ['用户问题', '第一行', '第二行 回复']
        fields = build_timeline_text(segments, file_name='realtime_session')
        assert fields['stm_hyp'].splitlines()[0] == (
            'realtime_session 1 user 0.000 1.000 用户问题')
        assert fields['stm_hyp'].splitlines()[1] == (
            'realtime_session 1 ai 1.500 2.000 第一行')
        assert fields['stm_hyp'].splitlines()[2] == (
            'realtime_session 1 ai 2.400 3.000 第二行 回复')
        assert fields['rttm_hyp'].splitlines()[1].endswith('第一行')

    def test_single_reply_multi_burst_splits_text_by_duration(self):
        """单条长回复被停顿切成多段：每段只携带该时段对应文字。"""
        text = '第一句话说得比较长一些。第二句稍微短一点。第三句收尾。'
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1000,
             'ai_start_ms': 1500, 'ai_end_ms': 9000,
             'ai_segments_ms': [[1500, 4500], [5000, 6500], [7000, 8500]],
             'question_text': '问题', 'reply_texts': [text],
             'reply_audio_ms': [7000]},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        ai = [s for s in segments if s['speaker'] == 'ai']
        assert len(ai) == 3
        joined = ''.join(s['text'] for s in ai)
        assert joined == text.replace(' ', '')
        # 每段时长不同 → 文本长度大致按比例且互不相同
        assert ai[0]['text'] != ai[1]['text'] != ai[2]['text']

    def test_short_reply_text_kept_on_each_burst(self):
        """回复文本过短（不足每段最小字符数）时不拆，避免出现单字片段。"""
        from shared.utils.timeline_text import split_text_by_durations
        assert split_text_by_durations('好的', [1.0, 0.5]) == ['好的', '好的']
        assert split_text_by_durations('', [1.0, 0.5]) == ['', '']
        assert split_text_by_durations('仅一段', [1.0]) == ['仅一段']

    def test_split_text_keeps_markdown_bold_paired(self):
        """切分点不落在 **加粗** 成对标记内部。"""
        from shared.utils.timeline_text import split_text_by_durations
        text = '**火车**和**飞机**都可以，看你更看重时间还是体验。'
        parts = split_text_by_durations(text, [2.0, 2.0])
        assert ''.join(parts) == text
        for part in parts:
            assert part.count('**') % 2 == 0

    def test_multi_reply_texts_pair_with_bursts(self):
        """同轮两次回复：回复文本按顺序对应两个 AI 语音片段，避免混到同一段。"""
        timeline = {'rounds': [
            {'round_number': 1, 'input_start_ms': 0, 'input_end_ms': 1000,
             'ai_start_ms': 1500, 'ai_end_ms': 3000,
             'ai_segments_ms': [[1500, 2000], [2400, 3000]],
             'reply_texts': ['第一轮回复', '第二轮回复']},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        ai = [s for s in segments if s['speaker'] == 'ai']
        assert [(s['start'], s['end'], s['text']) for s in ai] == [
            (1.5, 2.0, '第一轮回复'), (2.4, 3.0, '第二轮回复')]

    def test_multi_reply_boundary_splits_long_burst(self):
        """跨回复边界的 AI 片段按回复音频时长边界拆开，避免第二回复文本压到第一段。"""
        timeline = {'rounds': [
            {'round_number': 2, 'input_start_ms': 0, 'input_end_ms': 1000,
             'ai_start_ms': 5915, 'ai_end_ms': 42795,
             'ai_segments_ms': [[6120, 41136], [41373, 42401]],
             'reply_texts': ['第一次答复', '第二次答复'],
             'reply_audio_ms': [17200, 19680]},
        ]}
        segments = RealtimeSessionExecutor._timeline_segments(timeline)
        ai = [s for s in segments if s['speaker'] == 'ai']
        assert [(round(s['start'], 3), round(s['end'], 3), s['text']) for s in ai] == [
            (6.12, 23.115, '第一次答复'),
            (23.115, 41.136, '第二次答复'),
            (41.373, 42.401, '第二次答复'),
        ]

    def test_round_question_text_from_reference_params(self):
        case_config = {'reference_params': {
            'query@round:1': {'code': 'query', 'type': 'text', 'value': '第一个问题'},
            'query@round:2': {'code': 'query', 'type': 'text', 'value': '第二个问题'},
        }}
        assert RealtimeSessionExecutor._round_question_text(case_config, 1) == '第一个问题'
        assert RealtimeSessionExecutor._round_question_text(case_config, 2) == '第二个问题'
        assert RealtimeSessionExecutor._round_question_text({}, 1) == ''


class TestRealtimeTranscriptText:
    def test_qwen_audio_transcript_events_fill_answer_text(self):
        """Qwen realtime 音频转写事件 → AI 文本输出（STM hover 回复文本来源）。"""
        from api_test_service.infrastructure.adapters.realtime.transport.v1.realtime_ws_client import (
            RealtimeWSClient,
        )
        client = RealtimeWSClient('ws://stub')
        client._parse_event({'type': 'response.audio_transcript.delta', 'delta': '你好', 'ts': 1.0})
        client._parse_event({'type': 'response.audio_transcript.delta', 'delta': '世界', 'ts': 1.1})
        client._parse_event({'type': 'response.audio_transcript.done', 'transcript': '你好世界', 'ts': 1.2})
        assert client.output['text'] == '你好世界'

    def test_transcript_done_fallback_without_deltas(self):
        from api_test_service.infrastructure.adapters.realtime.transport.v1.realtime_ws_client import (
            RealtimeWSClient,
        )
        client = RealtimeWSClient('ws://stub')
        client._parse_event({'type': 'response.audio_transcript.done', 'transcript': '完整回复', 'ts': 1.0})
        assert client.output['text'] == '完整回复'


class TestAiBurstRanges:
    def test_pause_splits_and_small_gap_merges(self):
        from api_test_service.core.realtime_session_executor import _ai_burst_ranges
        # rate=1000Hz：每 100 帧 = 100ms = 200 字节
        plan = [
            (0, bytes(200)),
            (200, bytes(200)),    # 紧接，同一 burst
            (260, bytes(200)),    # 60ms 停顿 < 200ms → 合并（网络抖动）
            (1000, bytes(200)),   # 270ms 停顿 → 切开
        ]
        assert _ai_burst_ranges(plan, 1000) == [[0, 230], [500, 600]]

    def test_empty_plan_yields_empty(self):
        from api_test_service.core.realtime_session_executor import _ai_burst_ranges
        assert _ai_burst_ranges([], 1000) == []
        assert _ai_burst_ranges(None, 1000) == []
