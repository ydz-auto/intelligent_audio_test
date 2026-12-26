# -*- coding: utf-8 -*-
"""小艺对话驱动（xiaoyi_livechat v1/v2）结果类型回归守卫。

产品口径：小艺对话驱动的结果类型应全部为 real-time。
"""
import os

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from device_service.infrastructure.drivers.harmony.xiaoyi_livechat.v1 import Xiaoyilivechat
from device_service.infrastructure.drivers.harmony.xiaoyi_livechat.v2 import XiaoyilivechatV2


def _base_driver(cls):
    driver = cls.__new__(cls)
    driver._logs = []
    driver._log = lambda **kw: driver._logs.append(kw)
    return driver


class TestXiaoyiLivechatResultType:
    def test_v1_no_recording_branch_returns_real_time(self):
        driver = _base_driver(Xiaoyilivechat)
        driver._record_enabled = False
        driver._pcm_app = 'xiaoyi'
        driver._extract_playback_timestamps = lambda kwargs: {
            'start_ms': 0, 'end_ms': 0, 'detail': []}
        driver._pull_pcm_wav_oss = lambda *a, **k: ('user.wav', 'ai.wav')
        driver._voice_timeline_fields = lambda ts: {}
        driver.question_text = '问'
        driver.answer_text = '答'

        results = driver.get_results('SN', task_id=1, test_case_id='c1')

        assert len(results) == 1
        assert results[0]['success'] is True
        assert results[0]['result_type'] == 'real-time'

    def test_v2_no_reply_branch_returns_real_time(self):
        driver = _base_driver(XiaoyilivechatV2)
        driver._no_reply = True
        driver._extract_playback_timestamps = lambda kwargs: {
            'start_ms': 0, 'end_ms': 0, 'detail': []}

        results = driver.get_results('SN', task_id=1, test_case_id='c1')

        assert len(results) == 1
        assert results[0]['success'] is True
        assert results[0]['result_type'] == 'real-time'
