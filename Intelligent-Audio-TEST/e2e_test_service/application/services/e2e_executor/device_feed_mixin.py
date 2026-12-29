# -*- coding: utf-8 -*-
"""E2E 设备灌音（device_feed）与离线混音执行链路 Mixin。

任务级两个独立选择：
- audio_delivery：speaker（音箱播放） / device_feed（混音推送灌入设备）；
- mix_mode：realtime（实时混音） / offline（离线整段混音）。

四种组合的落点：
- speaker + realtime ：既有 audio_service/audio_driver 实时混音出音（play_round）；
- speaker + offline  ：shared.audio_mix 整段混音 → 混音文件经音箱播放；
- device_feed + offline：整段混音文件 → 设备驱动 feed_audio；
- device_feed + realtime：RenderAudioStream 逐 100ms chunk 混音 → 设备驱动 feed_audio_chunk 实时推送。

音画同构：各路径都产出与 play_round 一致的 ``PlaybackResultDTO.audio_timelines``，
后处理/采集/时延统计链路无需感知投递或混音方式差异。
"""
from __future__ import annotations

import time

from shared.infrastructure.base_executor import TaskStopSignal
from e2e_test_service.domain.dto import PlaybackResultDTO
from e2e_test_service.infrastructure.acl.playback_acl_repository_impl import (
    PlaybackAclRepositoryImpl,
    PlaybackFailedError,
)
from shared.models.common_enums import AudioMixMode
from . import device_feed as feed_mod


class DeviceFeedMixin:
    """音频投递方式（speaker/device_feed）× 混音方式（realtime/offline）执行分流"""

    def _delivery_extra_params(self, round_number=None, round_algo_params=None):
        """透传给设备驱动的灌音参数（任务级 device_feed 配置 + 轮次参数）。"""
        extra = dict(round_algo_params or {})
        if round_number is not None:
            extra['round_number'] = round_number
        delivery_cfg = (getattr(self, '_task_config', None) or {}).get('device_feed')
        if isinstance(delivery_cfg, dict):
            # 任务级投递配置（如设备侧通道/端点参数）整体透传，驱动按需读取
            extra.update(delivery_cfg)
        return extra

    def _wait_until(self, task_id, deadline) -> bool:
        """可被停止/暂停打断地等待到 deadline；停止返回 False（由调用方收口）。"""
        while time.time() < deadline:
            try:
                self._handle_control(task_id)
            except TaskStopSignal:
                return False
            remaining = deadline - time.time()
            time.sleep(min(0.5, max(0.0, remaining)))
        return True

    def _wait_feed_seconds(self, task_id, seconds) -> bool:
        return self._wait_until(task_id, time.time() + max(0.0, float(seconds or 0.0)))

    def _mix_and_feed(self, task_id, round_config, case_config, round_algo_params,
                      test_case_id, round_number, device_info_list,
                      target_format):
        """离线混音 → 灌入组内全部设备 → 返回 (artifact, feed_start_epoch)。"""
        try:
            artifact = feed_mod.mix_round_to_storage(
                task_id, round_config, case_config,
                round_algo_params=round_algo_params,
                test_case_id=test_case_id,
                round_number=round_number,
                target_format=target_format,
            )
        except Exception as e:
            raise PlaybackFailedError(f"离线混音失败: {e}") from e

        feed_start = time.time()
        ok = self._device_manager.feed_audio_devices(
            device_info_list, task_id, test_case_id=test_case_id,
            audio_path=artifact.storage_path,
            audio_format=artifact.format_info(),
            duration_s=artifact.duration_s,
            extra_params=self._delivery_extra_params(
                round_number=round_number, round_algo_params=round_algo_params),
        )
        if not ok:
            raise PlaybackFailedError(
                "混音音频灌入设备失败（驱动未实现 feed_audio 或设备不可用）")
        return artifact, feed_start

    def _play_round_device_feed(self, task_id, round_config, case_config,
                                round_algo_params, test_case_id, round_number,
                                device_info_list) -> PlaybackResultDTO:
        """device_feed 路径的「本轮投递」：按 mix_mode 选择离线/实时混音推送。"""
        target_format = feed_mod.resolve_target_format(
            getattr(self, '_task_config', None))
        if feed_mod.resolve_mix_mode(getattr(self, '_task_config', None)) == AudioMixMode.OFFLINE.value:
            artifact, feed_start = self._mix_and_feed(
                task_id, round_config, case_config, round_algo_params,
                test_case_id, round_number, device_info_list, target_format)
            timelines = feed_mod.materialize_timelines(artifact, feed_start)
            self._log(
                level='INFO',
                content=(f"第 {round_number} 轮设备灌音（离线混音）已下发: "
                         f"duration={artifact.duration_s:.2f}s, "
                         f"format={artifact.sample_rate}Hz/{artifact.bit_depth}/"
                         f"{artifact.channels}ch/{artifact.container}, "
                         f"path={artifact.storage_path}"),
                task_id=task_id, test_case_id=test_case_id,
            )
            self._wait_feed_seconds(task_id, artifact.duration_s)
        else:
            timelines = self._stream_and_feed(
                task_id, round_config, case_config, round_algo_params,
                test_case_id, round_number, device_info_list, target_format)
        return PlaybackResultDTO(
            task_id=str(task_id),
            test_case_id=test_case_id,
            round_number=round_number,
            success=True,
            audio_timelines=timelines,
        )

    def _stream_and_feed(self, task_id, round_config, case_config,
                         round_algo_params, test_case_id, round_number,
                         device_info_list, target_format):
        """realtime 混音 + device_feed：逐 100ms chunk 流式混音并实时推送设备。

        按 chunk 窗口时长做实时节奏推进（可被停止打断），等价于音箱实时混音的
        时间语义，只是输出端由声卡换成设备驱动 ``feed_audio_chunk``。
        """
        try:
            artifact, chunks = feed_mod.stream_round_chunks(
                task_id, round_config, case_config,
                round_algo_params=round_algo_params,
                target_format=target_format,
            )
        except Exception as e:
            raise PlaybackFailedError(f"实时混音失败: {e}") from e

        chunk_ms = artifact.chunk_duration_ms or 100
        feed_start = time.time()
        self._log(
            level='INFO',
            content=(f"第 {round_number} 轮设备灌音（实时混音）开始: "
                     f"duration={artifact.duration_s:.2f}s, chunk={chunk_ms}ms, "
                     f"format={artifact.sample_rate}Hz/{artifact.bit_depth}/"
                     f"{artifact.channels}ch"),
            task_id=task_id, test_case_id=test_case_id,
        )
        stopped = False
        try:
            for chunk in chunks:
                try:
                    self._handle_control(task_id)
                except TaskStopSignal:
                    stopped = True
                    break
                sequence = int(chunk.get('sequence', 0))
                ok = self._device_manager.feed_audio_chunk_devices(
                    device_info_list, task_id, test_case_id=test_case_id,
                    chunk_b64=chunk.get('data', ''),
                    sequence=sequence,
                    is_last=bool(chunk.get('is_last', False)),
                    chunk_duration_ms=chunk_ms,
                    audio_format=artifact.format_info(),
                    duration_s=artifact.duration_s,
                    extra_params=self._delivery_extra_params(
                        round_number=round_number,
                        round_algo_params=round_algo_params),
                )
                if not ok:
                    raise PlaybackFailedError(
                        "实时混音分片灌入设备失败（驱动未实现 feed_audio_chunk 或设备不可用）")
                # 实时节奏：第 sequence 个 chunk 推送后等到 (sequence+1)*chunk 窗口
                deadline = feed_start + (sequence + 1) * chunk_ms / 1000.0
                if not self._wait_until(task_id, deadline):
                    stopped = True
                    break
        except PlaybackFailedError:
            raise
        except Exception as e:
            raise PlaybackFailedError(f"实时混音推送异常: {e}") from e

        if not stopped:
            # 末窗补齐可能略超总时长；再等到混音总时长结束
            self._wait_until(task_id, feed_start + artifact.duration_s)
        return feed_mod.materialize_timelines(artifact, feed_start)

    def _resolve_primary_playback_device_id(self, round_config, case_config,
                                            round_algo_params=None):
        """离线混音+音箱播放：取本轮首个可用播放设备（混音文件为单路输出）。"""
        def _first_id(values):
            for value in values or []:
                if value in (None, ''):
                    continue
                try:
                    return int(value)
                except (TypeError, ValueError):
                    continue
            return None

        audios = round_config.get('audios') or []
        audio_ids = [
            (a or {}).get('playback_device_id')
            for a in audios if isinstance(a, dict)
        ]
        device_id = _first_id(audio_ids)
        if device_id is not None:
            return device_id

        for block in (
            round_config.get('background_noise'),
            (audios[0].get('background_noise') if audios and isinstance(audios[0], dict) else None),
            case_config.get('background_noise'),
        ):
            if isinstance(block, dict):
                device_id = _first_id(block.get('device_ids'))
                if device_id is not None:
                    return device_id

        interferers = (round_algo_params or {}).get('interferers') \
            or round_config.get('interferers') \
            or ((audios[0].get('interferers') if audios and isinstance(audios[0], dict) else None))
        for interferer in interferers or []:
            if not isinstance(interferer, dict):
                continue
            device_cfg = interferer.get('device') if isinstance(interferer.get('device'), dict) else {}
            device_id = _first_id([interferer.get('playback_device_id'), device_cfg.get('id')])
            if device_id is not None:
                return device_id
        return None

    def _play_round_speaker_offline(self, task_id, round_config, case_config,
                                    round_algo_params, test_case_id, round_number,
                                    device_info_list) -> PlaybackResultDTO:
        """speaker + offline：离线混音成文件后经音箱播放（一次性播出混音成品）。"""
        target_format = feed_mod.resolve_target_format(
            getattr(self, '_task_config', None))
        try:
            artifact = feed_mod.mix_round_to_storage(
                task_id, round_config, case_config,
                round_algo_params=round_algo_params,
                test_case_id=test_case_id,
                round_number=round_number,
                target_format=target_format,
            )
        except Exception as e:
            raise PlaybackFailedError(f"离线混音失败: {e}") from e

        playback_device_id = self._resolve_primary_playback_device_id(
            round_config, case_config, round_algo_params)
        if playback_device_id is None:
            raise PlaybackFailedError(
                "离线混音+音箱播放需要本轮至少配置一个播放设备（playback_device_id/device_ids）")

        play_repo = PlaybackAclRepositoryImpl()
        timeout = max(60.0, artifact.duration_s * 1.2 + 180.0)
        result = play_repo.play_mixed_audio(
            task_id=task_id,
            audio_path=artifact.storage_path,
            playback_device_id=playback_device_id,
            duration_s=artifact.duration_s,
            round_number=round_number,
            timeout=timeout,
        )
        if not result:
            raise PlaybackFailedError("离线混音文件音箱播放失败")

        start_epoch = float(result.get('start_time') or time.time())
        timelines = feed_mod.materialize_timelines(artifact, start_epoch)
        self._log(
            level='INFO',
            content=(f"第 {round_number} 轮离线混音已经音箱播放: device={playback_device_id}, "
                     f"duration={artifact.duration_s:.2f}s, path={artifact.storage_path}"),
            task_id=task_id, test_case_id=test_case_id,
        )
        return PlaybackResultDTO(
            task_id=str(task_id),
            test_case_id=test_case_id,
            round_number=round_number,
            success=True,
            audio_timelines=timelines,
        )

    def _register_voiceprint_device_feed(self, task_id, voiceprint_config,
                                         test_case_id, device_info_list) -> bool:
        """device_feed 模式下的声纹注册：混音灌入声纹音频并等待注册窗口。"""
        audio_id = voiceprint_config.get('audio_id')
        if not audio_id:
            self._log(level='WARNING', content='设备灌音声纹缺少 audio_id，跳过',
                      task_id=task_id, test_case_id=test_case_id)
            return True
        spl = voiceprint_config.get('spl', 70.0)
        wait_time = float(voiceprint_config.get('wait_time', 5.0) or 0.0)
        target_format = feed_mod.resolve_target_format(
            getattr(self, '_task_config', None))
        synthetic_round = {
            'audios': [{'audio_id': audio_id, 'spl': spl, 'play_order': 0}],
        }
        try:
            artifact, _feed_start = self._mix_and_feed(
                task_id, synthetic_round, {}, {},
                test_case_id, 0, device_info_list, target_format)
        except Exception as e:
            self._log(level='ERROR', content=f"设备灌音声纹注册失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)
            return False
        if not self._wait_feed_seconds(task_id, wait_time):
            # 等待期间收到停止指令：上抛停止信号（由用例级 catch 落 STOPPED）
            self._handle_control(task_id)
            return False
        self._log(level='INFO', content=f"设备灌音声纹注册完成（等待 {wait_time}s）",
                  task_id=task_id, test_case_id=test_case_id)
        return True

    def _register_voiceprint_speaker_offline(self, task_id, voiceprint_config,
                                             test_case_id, device_info_list) -> bool:
        """speaker + offline：声纹音频离线混音成文件后经音箱播放。"""
        audio_id = voiceprint_config.get('audio_id')
        playback_device_id = voiceprint_config.get('playback_device_id')
        if not audio_id or not playback_device_id:
            self._log(level='WARNING', content='离线混音声纹配置不完整，跳过',
                      task_id=task_id, test_case_id=test_case_id)
            return True
        spl = voiceprint_config.get('spl', 70.0)
        wait_time = float(voiceprint_config.get('wait_time', 5.0) or 0.0)
        target_format = feed_mod.resolve_target_format(
            getattr(self, '_task_config', None))
        synthetic_round = {
            'audios': [{'audio_id': audio_id, 'spl': spl, 'play_order': 0,
                        'playback_device_id': playback_device_id}],
        }
        try:
            artifact = feed_mod.mix_round_to_storage(
                task_id, synthetic_round, {},
                test_case_id=test_case_id, round_number=0,
                target_format=target_format)
            play_repo = PlaybackAclRepositoryImpl()
            result = play_repo.play_mixed_audio(
                task_id=task_id,
                audio_path=artifact.storage_path,
                playback_device_id=int(playback_device_id),
                duration_s=artifact.duration_s,
                round_number=0,
                timeout=max(60.0, artifact.duration_s * 1.2 + 180.0),
            )
        except Exception as e:
            self._log(level='ERROR', content=f"离线混音声纹注册失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)
            return False
        if not result:
            self._log(level='ERROR', content='离线混音声纹注册播放失败',
                      task_id=task_id, test_case_id=test_case_id)
            return False
        if not self._wait_feed_seconds(task_id, wait_time):
            self._handle_control(task_id)
            return False
        self._log(level='INFO', content=f"离线混音声纹注册完成（等待 {wait_time}s）",
                  task_id=task_id, test_case_id=test_case_id)
        return True
