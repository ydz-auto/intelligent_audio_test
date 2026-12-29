# -*- coding: utf-8 -*-
"""任务级音频投递方式（audio_delivery）与设备灌音（device_feed）链路单测。

覆盖：
- 投递方式解析：缺省/未知回落 speaker，device_feed 生效
- E2E 轮次配置 → shared.audio_mix render_config（干声/噪声/干扰人/延迟归一）
- 离线混音产物（wav）与相对时间轴落绝对时间戳
- device_feed 执行：混音 → 经 E2EDeviceManager.feed_audio_devices 灌入 → 等时长
- 灌音失败明确抛 PlaybackFailedError；等待可被停止打断
- 设备驱动 feed_audio 默认不支持 / mock 模式放行
"""
import io
import os
import wave
from unittest.mock import MagicMock

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from e2e_test_service.application.services.e2e_executor import device_feed as feed_mod
from e2e_test_service.application.services.e2e_executor.device_feed import (
    FeedAudioArtifact,
    build_render_config,
    effective_task_config_for_device,
    materialize_timelines,
    mix_round_to_storage,
    resolve_audio_delivery_mode,
    resolve_effective_audio_config,
    resolve_mix_mode,
    resolve_target_format,
    stream_round_chunks,
)
from e2e_test_service.application.services.e2e_executor.executor import E2EExecutor
from e2e_test_service.infrastructure.acl.playback_acl_repository_impl import (
    PlaybackFailedError,
)
from shared.infrastructure.base_executor import TaskStopSignal
from shared.models.common_enums import AudioDeliveryMode


def _wav_bytes(seconds=0.2, rate=16000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b'\x01\x00' * int(rate * seconds) * channels)
    return buf.getvalue()


class TestResolveMode:
    def test_default_is_speaker(self):
        assert resolve_audio_delivery_mode(None) == AudioDeliveryMode.SPEAKER.value
        assert resolve_audio_delivery_mode({}) == AudioDeliveryMode.SPEAKER.value

    def test_device_feed(self):
        assert resolve_audio_delivery_mode(
            {'audio_delivery': 'device_feed'}) == AudioDeliveryMode.DEVICE_FEED.value

    def test_unknown_falls_back_speaker(self):
        assert resolve_audio_delivery_mode(
            {'audio_delivery': 'whatever'}) == AudioDeliveryMode.SPEAKER.value

    def test_target_format_override(self):
        fmt = resolve_target_format({'device_feed_format': {'sample_rate': 8000, 'channels': 2}})
        assert fmt['sample_rate'] == 8000
        assert fmt['channels'] == 2
        assert fmt['bit_depth'] == 's16'
        assert fmt['container'] == 'wav'

    def test_mix_mode_defaults_follow_delivery(self):
        assert resolve_mix_mode({}) == 'realtime'
        assert resolve_mix_mode({'audio_delivery': 'speaker'}) == 'realtime'
        assert resolve_mix_mode({'audio_delivery': 'device_feed'}) == 'offline'
        assert resolve_mix_mode(
            {'audio_delivery': 'device_feed', 'mix_mode': 'realtime'}) == 'realtime'
        assert resolve_mix_mode(
            {'audio_delivery': 'speaker', 'mix_mode': 'offline'}) == 'offline'
        assert resolve_mix_mode({'mix_mode': 'bad'}) == 'realtime'

    def test_per_device_audio_modes_override(self):
        cfg = {
            'audio_delivery': 'speaker',
            'mix_mode': 'realtime',
            'device_audio_modes': {
                '1': {'audio_delivery': 'device_feed', 'mix_mode': 'offline'},
                '2': {'mix_mode': 'offline'},
                '3': {'audio_delivery': 'bad', 'mix_mode': 'bad'},
            },
        }
        assert resolve_effective_audio_config(cfg, 1) == ('device_feed', 'offline')
        assert resolve_effective_audio_config(cfg, '2') == ('speaker', 'offline')
        # 未配置/非法覆盖：沿用任务级默认
        assert resolve_effective_audio_config(cfg, 3) == ('speaker', 'realtime')
        assert resolve_effective_audio_config(cfg, 4) == ('speaker', 'realtime')
        assert effective_task_config_for_device(cfg, 1)['audio_delivery'] == 'device_feed'


class TestBuildRenderConfig:
    def _lookup(self, audio_id):
        return {
            'file_path': f'local://case_result/a{audio_id}.wav',
            'sample_rate': 16000,
            'duration': 0.5,
            'audio_type': 'noise' if audio_id == 99 else 'dry',
        }

    def test_audios_noise_interferers_normalized(self):
        round_config = {
            'audios': [
                {'audio_id': 1, 'spl': 65, 'play_order': 0, 'playback_device_id': 10},
                {'audio_id': 99, 'spl': 60, 'play_order': 1},  # noise 类型资源不作为干声
            ],
            'audios_extra': None,
            'interferers': [
                {'audio_id': 2, 'spl': 55, 'start_delay': 2, 'loop': True},
                {'audio': {'id': 3}, 'spl': 50, 'start_delay': 1500},
            ],
        }
        case_config = {
            'background_noise': {'audio_id': 4, 'spl': 45},
            'algorithm_params': {'overlap_rate': 0.2, 'overlap_time': 0.5},
        }
        config = build_render_config(
            't1', round_config, case_config,
            round_algo_params={'overlap_rate': 0.3},
            audio_lookup=self._lookup,
        )
        # 干声只剩 id=1（id=99 noise 类型被跳过）
        assert [a['audio_id'] for a in config['audios']] == [1, 2, 3]
        assert config['audios'][0]['type'] == 'speaker'
        assert config['audios'][0]['file_path'].endswith('a1.wav')
        # 干扰人延迟归一为毫秒：2s -> 2000ms；1500 视为毫秒
        assert config['audios'][1]['type'] == 'interferer'
        assert config['audios'][1]['delay'] == 2000.0
        assert config['audios'][1]['loop'] is True
        assert config['audios'][2]['delay'] == 1500.0
        # case 级背景噪声优先，loop 默认 True
        noise = config['round_noise']
        assert noise['audio_id'] == 4
        assert noise['type'] == 'noise'
        assert noise['loop'] is True
        # 轮次算法参数优先于 case
        assert config['overlap_rate'] == 0.3
        assert config['overlap_time'] == 0.5

    def test_no_audio_returns_empty(self):
        config = build_render_config('t1', {'audios': []}, {}, audio_lookup=self._lookup)
        assert config['audios'] == []
        assert 'round_noise' not in config


class TestMixRound:
    def test_mix_writes_wav_and_builds_timelines(self, monkeypatch):
        wav = _wav_bytes(seconds=0.2, rate=16000)
        monkeypatch.setattr(
            'shared.audio_mix.orchestrator.AudioStreamOrchestrator._load_source_pcm',
            lambda self, cfg: (wav, {'sample_rate': 16000, 'channels': 1, 'duration': 0.2}),
        )
        saved = {}

        class StorageStub:
            def save_bytes(self, data, category, key, content_type=None):
                saved.update(data=data, category=category, key=key,
                             content_type=content_type)
                return f'oss://{category}/{key}'

        round_config = {'audios': [{'audio_id': 1, 'spl': 65, 'play_order': 0}]}
        artifact = mix_round_to_storage(
            't1', round_config, {},
            test_case_id='c1', round_number=1,
            target_format={'sample_rate': 16000, 'bit_depth': 's16',
                           'channels': 1, 'container': 'wav'},
            audio_lookup=lambda aid: {'file_path': 'oss://audios/a1.wav',
                                      'sample_rate': 16000, 'duration': 0.2},
            storage_backend=StorageStub(),
        )
        assert artifact.container == 'wav'
        assert artifact.sample_rate == 16000
        assert artifact.channels == 1
        assert 0.1 < artifact.duration_s < 0.3
        assert artifact.storage_path.startswith('oss://case_result/device_feed/t1/c1/')
        assert saved['data'][:4] == b'RIFF'
        assert len(artifact.timeline_specs) == 1
        spec = artifact.timeline_specs[0]
        assert spec['config']['audio_id'] == 1
        assert spec['config']['type'] == 'speaker'
        assert spec['start'] == 0.0

        timelines = materialize_timelines(artifact, 1000.0)
        assert timelines[0]['playback_start_time_ms'] == 1_000_000
        assert timelines[0]['actual_play_time'] == 1000.0
        assert timelines[0]['playback_end_time_ms'] > 1_000_000

    def test_mix_empty_raises(self):
        with pytest.raises(ValueError):
            mix_round_to_storage('t1', {'audios': []}, {},
                                 audio_lookup=lambda aid: None,
                                 storage_backend=MagicMock())

    def test_stream_round_chunks_emits_windowed_pcm(self, monkeypatch):
        wav = _wav_bytes(seconds=0.2, rate=16000)
        monkeypatch.setattr(
            'shared.audio_mix.orchestrator.AudioStreamOrchestrator._load_source_pcm',
            lambda self, cfg: (wav, {'sample_rate': 16000, 'channels': 1, 'duration': 0.2}),
        )
        artifact, chunks = stream_round_chunks(
            't1', {'audios': [{'audio_id': 1, 'spl': 65, 'play_order': 0}]}, {},
            target_format={'sample_rate': 16000, 'bit_depth': 's16',
                           'channels': 1, 'container': 'pcm'},
            audio_lookup=lambda aid: {'file_path': 'oss://audios/a1.wav',
                                      'sample_rate': 16000, 'duration': 0.2},
        )
        out = list(chunks)
        assert artifact.storage_path == ''
        assert artifact.container == 'pcm'
        assert artifact.chunk_duration_ms == 100
        assert artifact.duration_s > 0
        assert len(out) >= 2
        assert [c['sequence'] for c in out] == list(range(len(out)))
        assert out[-1]['is_last'] is True
        assert out[0]['data']


class TestDeviceFeedMixin:
    def _host(self):
        ex = E2EExecutor.__new__(E2EExecutor)
        ex._log = MagicMock()
        ex._device_manager = MagicMock()
        ex._handle_control = MagicMock()
        ex._task_config = {'audio_delivery': 'device_feed',
                           'device_feed': {'channel': 'mic_in'}}
        return ex

    def test_play_round_device_feed_feeds_and_returns_timelines(self, monkeypatch):
        ex = self._host()
        ex._device_manager.feed_audio_devices.return_value = True
        calls = []

        def fake_mix(*args, **kwargs):
            calls.append(kwargs)
            return FeedAudioArtifact(
                storage_path='oss://case_result/device_feed/x.wav',
                container='wav', sample_rate=16000, bit_depth='s16', channels=1,
                duration_s=0.0,
                timeline_specs=[{
                    'config': {'audio_id': 1, 'play_order': 0, 'type': 'speaker',
                               'is_noise': False},
                    'audio': None, 'file': '', 'start': 0.0, 'end': 0.2,
                    'timeline_duration': 0.2, 'is_noise': False,
                }],
            )

        monkeypatch.setattr(feed_mod, 'mix_round_to_storage', fake_mix)
        result = ex._play_round_device_feed(
            't1', {'audios': [{'audio_id': 1}]}, {}, {'foo_param': 'bar'},
            'c1', 1, [{'device_sn': 'SN1'}])

        assert result.success is True
        assert len(result.audio_timelines) == 1
        assert result.audio_timelines[0]['playback_start_time_ms'] > 0
        ex._device_manager.feed_audio_devices.assert_called_once()
        feed_kwargs = ex._device_manager.feed_audio_devices.call_args.kwargs
        assert feed_kwargs['audio_path'] == 'oss://case_result/device_feed/x.wav'
        assert feed_kwargs['audio_format']['container'] == 'wav'
        assert feed_kwargs['extra_params']['channel'] == 'mic_in'
        assert feed_kwargs['extra_params']['foo_param'] == 'bar'
        assert feed_kwargs['extra_params']['round_number'] == 1
        assert calls[0]['round_number'] == 1

    def test_feed_failure_raises_playback_failed(self, monkeypatch):
        ex = self._host()
        ex._device_manager.feed_audio_devices.return_value = False
        monkeypatch.setattr(
            feed_mod, 'mix_round_to_storage',
            lambda *a, **k: FeedAudioArtifact(
                storage_path='oss://x.wav', container='wav', sample_rate=16000,
                bit_depth='s16', channels=1, duration_s=0.1, timeline_specs=[]))
        with pytest.raises(PlaybackFailedError):
            ex._play_round_device_feed('t1', {}, {}, {}, 'c1', 1, [{'device_sn': 'SN1'}])

    def test_mix_failure_raises_playback_failed(self, monkeypatch):
        ex = self._host()
        monkeypatch.setattr(
            feed_mod, 'mix_round_to_storage',
            lambda *a, **k: (_ for _ in ()).throw(ValueError('no audio')))
        with pytest.raises(PlaybackFailedError):
            ex._play_round_device_feed('t1', {}, {}, {}, 'c1', 1, [{'device_sn': 'SN1'}])

    def test_wait_interruptible_by_stop(self):
        ex = self._host()
        ex._handle_control = MagicMock(side_effect=TaskStopSignal('stopped'))
        assert ex._wait_feed_seconds('t1', 5.0) is False
        # 剩余 5 秒不应阻塞 sleep（首拍即停止）
        ex._handle_control.assert_called_once()

    def test_play_round_device_feed_realtime_streams_chunks(self, monkeypatch):
        ex = self._host()
        ex._task_config = {'audio_delivery': 'device_feed', 'mix_mode': 'realtime'}
        ex._device_manager.feed_audio_chunk_devices.return_value = True
        artifact = FeedAudioArtifact(
            storage_path='', container='pcm', sample_rate=16000,
            bit_depth='s16', channels=1, duration_s=0.001,
            timeline_specs=[{
                'config': {'audio_id': 1, 'play_order': 0, 'type': 'speaker',
                           'is_noise': False},
                'audio': None, 'file': '', 'start': 0.0, 'end': 0.001,
                'timeline_duration': 0.001, 'is_noise': False,
            }],
            chunk_duration_ms=1,
        )
        monkeypatch.setattr(
            feed_mod, 'stream_round_chunks',
            lambda *a, **k: (artifact, iter([
                {'sequence': 0, 'data': 'AAAA', 'is_last': True}])))
        result = ex._play_round_device_feed(
            't1', {'audios': [{'audio_id': 1}]}, {}, {}, 'c1', 1, [{'device_sn': 'SN1'}])
        assert result.success is True
        assert len(result.audio_timelines) == 1
        ex._device_manager.feed_audio_chunk_devices.assert_called_once()
        kwargs = ex._device_manager.feed_audio_chunk_devices.call_args.kwargs
        assert kwargs['chunk_b64'] == 'AAAA'
        assert kwargs['sequence'] == 0
        assert kwargs['is_last'] is True
        assert kwargs['chunk_duration_ms'] == 1

    def test_realtime_chunk_failure_raises_playback_failed(self, monkeypatch):
        ex = self._host()
        ex._task_config = {'audio_delivery': 'device_feed', 'mix_mode': 'realtime'}
        ex._device_manager.feed_audio_chunk_devices.return_value = False
        artifact = FeedAudioArtifact(
            storage_path='', container='pcm', sample_rate=16000,
            bit_depth='s16', channels=1, duration_s=0.001,
            timeline_specs=[], chunk_duration_ms=1)
        monkeypatch.setattr(
            feed_mod, 'stream_round_chunks',
            lambda *a, **k: (artifact, iter([
                {'sequence': 0, 'data': 'AAAA', 'is_last': True}])))
        with pytest.raises(PlaybackFailedError):
            ex._play_round_device_feed(
                't1', {'audios': [{'audio_id': 1}]}, {}, {}, 'c1', 1,
                [{'device_sn': 'SN1'}])

    def test_play_round_speaker_offline_plays_mixed_file(self, monkeypatch):
        from e2e_test_service.infrastructure.acl.playback_acl_repository_impl import (
            PlaybackAclRepositoryImpl,
        )
        ex = self._host()
        ex._task_config = {'audio_delivery': 'speaker', 'mix_mode': 'offline'}
        artifact = FeedAudioArtifact(
            storage_path='oss://case_result/device_feed/t1/c1/round_1.wav',
            container='wav', sample_rate=16000, bit_depth='s16', channels=1,
            duration_s=0.1,
            timeline_specs=[{
                'config': {'audio_id': 1, 'play_order': 0, 'type': 'speaker',
                           'is_noise': False},
                'audio': None, 'file': '', 'start': 0.0, 'end': 0.1,
                'timeline_duration': 0.1, 'is_noise': False,
            }])
        monkeypatch.setattr(feed_mod, 'mix_round_to_storage', lambda *a, **k: artifact)
        captured = {}

        def fake_play(self, **kwargs):
            captured.update(kwargs)
            return {'start_time': 1000.0}

        monkeypatch.setattr(PlaybackAclRepositoryImpl, 'play_mixed_audio', fake_play)
        result = ex._play_round_speaker_offline(
            't1', {'audios': [{'audio_id': 1, 'playback_device_id': 7}]},
            {}, {}, 'c1', 1, [{'device_sn': 'SN1'}])
        assert captured['playback_device_id'] == 7
        assert captured['audio_path'].endswith('round_1.wav')
        assert captured['duration_s'] == 0.1
        assert result.audio_timelines[0]['playback_start_time_ms'] == 1_000_000

    def test_speaker_offline_without_playback_device_raises(self, monkeypatch):
        ex = self._host()
        ex._task_config = {'audio_delivery': 'speaker', 'mix_mode': 'offline'}
        monkeypatch.setattr(
            feed_mod, 'mix_round_to_storage',
            lambda *a, **k: FeedAudioArtifact(
                storage_path='oss://x.wav', container='wav', sample_rate=16000,
                bit_depth='s16', channels=1, duration_s=0.1, timeline_specs=[]))
        with pytest.raises(PlaybackFailedError):
            ex._play_round_speaker_offline(
                't1', {'audios': [{'audio_id': 1}]}, {}, {}, 'c1', 1,
                [{'device_sn': 'SN1'}])


class TestDriverFeedAudio:
    def test_base_driver_default_unsupported(self):
        from device_service.infrastructure.drivers.base_driver import BaseDeviceDriver
        driver = BaseDeviceDriver()
        driver._log = MagicMock()
        assert driver.feed_audio('SN1') is False

    def test_base_driver_mock_mode_allows(self):
        from device_service.infrastructure.drivers.base_driver import BaseDeviceDriver
        driver = BaseDeviceDriver()
        driver._log = MagicMock()
        driver.set_mock_mode(True)
        assert driver.feed_audio('SN1') is True
        assert driver.feed_audio_chunk('SN1', chunk_b64='AAAA', sequence=0) is True

    def test_base_driver_chunk_default_unsupported(self):
        from device_service.infrastructure.drivers.base_driver import BaseDeviceDriver
        driver = BaseDeviceDriver()
        driver._log = MagicMock()
        assert driver.feed_audio_chunk('SN1', chunk_b64='AAAA', sequence=0) is False
