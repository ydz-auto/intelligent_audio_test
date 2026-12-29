"""
PlaybackOrchestrator - 音频播放编排器

统一处理主讲人、噪声、干扰人等音频类型的配置构建、设备绑定、
SPL 增益计算和时间轴调度，最终调用 AudioEngine 播放。

调用方只需传高层配置（round_config / preview_config），不再关心底层细节。

配置构建逻辑已拆分到 playback_config_builder.py。
"""

import os
import time
import threading

from audio_service.infrastructure.audio.audio_engine import audio_service as _default_audio_service
from shared.audio_mix.timeline import (
    build_audio_timelines,
    build_speakers_map_from_dry_audios,
    get_audio_configs_for_offset,
    calculate_speaker_aware_audio_delays,
)
from shared.utils.log_handler import log_not_emit
from audio_service.infrastructure.audio.playback_config_builder import (
    resolve_dry_audios,
    build_noise_info,
    build_dry_configs,
    build_noise_play_configs,
    build_interferer_configs,
    PlaybackDeviceOfflineError,
    format_offline_devices_message,
    prepare_preview_playback_info,
    resolve_spl_gain,
    extract_overlap_rate,
    extract_overlap_time,
    find_device_obj,
    _resolve_audio_file_path,
)


class PlaybackOrchestrator:
    """
    音频播放编排器。

    职责：
    - 接收高层配置（round_config / preview_config）
    - 调用 playback_config_builder 构建各类音频配置
    - 调用 AudioEngine.play_overlap() 执行播放

    不包含：
    - PyAudio 流操作（在 AudioDriver）
    - 时间轴计算细节（在 audio_timeline 模块函数）
    - 配置构建细节（在 playback_config_builder 模块函数）
    """

    def __init__(self, audio_service=None):
        self.audio_service = audio_service or _default_audio_service
        # 全局背景噪声 player 标识，用于独立启停
        self._bg_noise_player_type = 'global_noise'
        # 全局背景噪声启停打点：task_id_key -> {'audio_id', 'start_ms', 'end_ms'}
        self._bg_noise_timestamps = {}

    # ------------------------------------------------------------------ #
    #                           高层 API                                  #
    # ------------------------------------------------------------------ #

    # 配置中播放设备主键字段（用例/轮次配置共用）
    PLAYBACK_DEVICE_ID_KEY = 'playback_device_id'

    def play_round(self, round_config, task_id,
                   case_config=None, test_case_id=None, round_number=None,
                   audio_local_paths=None):
        """播放一轮 E2E 测试音频（先按播放设备加互斥锁再执行）。

        播放设备与被测设备必须同实验室（由 e2e_test_service 换绑保证，见
        lab_playback_binding）。同一只音箱同一时刻只允许一轮播放：同实验室
        并行用例在此排队串行出音，不同实验室用不同音箱仍然并行。
        """
        playback_device_ids = self.collect_playback_device_ids(round_config)
        locks = self._acquire_playback_device_locks(
            task_id, playback_device_ids, round_number=round_number)
        if locks is None:
            return None
        try:
            return self._play_round_body(
                round_config, task_id, case_config=case_config,
                test_case_id=test_case_id, round_number=round_number,
                audio_local_paths=audio_local_paths,
            )
        finally:
            self._release_playback_device_locks(locks)

    @staticmethod
    def collect_playback_device_ids(config):
        """递归收集配置中的 playback_device_id（主讲人 / 噪声 / 干扰人）"""
        device_ids = []

        def walk(node):
            if isinstance(node, dict):
                raw = node.get(PlaybackOrchestrator.PLAYBACK_DEVICE_ID_KEY)
                if raw not in (None, ''):
                    try:
                        device_id = int(raw)
                    except (TypeError, ValueError):
                        device_id = None
                    if device_id is not None and device_id not in device_ids:
                        device_ids.append(device_id)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(config or {})
        return device_ids

    def _acquire_playback_device_locks(self, task_id, playback_device_ids,
                                       round_number=None):
        """按播放设备抢占互斥锁（按 id 排序，避免交叉加锁死锁）

        Returns:
            list: 已获取的锁（空列表 = 无需加锁，配置里没有播放设备）；
            None: 有设备被占用（等待超时，本轮不播放）
        """
        from shared.infrastructure.config import BaseConfig
        from shared.models.common_enums import RedisKeyPrefix
        from shared.utils.distributed_coordinator import DistributedLock

        if not playback_device_ids:
            return []
        round_tag = f'R{round_number}' if round_number else 'R?'
        ttl = int(getattr(BaseConfig, 'PLAYBACK_DEVICE_LOCK_TTL_SECONDS', 1800))
        wait_seconds = int(getattr(BaseConfig, 'PLAYBACK_DEVICE_LOCK_WAIT_SECONDS', 900))

        locks = []
        for device_id in sorted(playback_device_ids):
            lock = DistributedLock(
                f'{RedisKeyPrefix.PLAYBACK_DEVICE_LOCK.value}:{device_id}',
                ttl=ttl, retry_timeout=wait_seconds,
            )
            if not lock.acquire(blocking=True):
                self._log(
                    'ERROR',
                    f'[play_round {round_tag}] 播放设备 {device_id} 正被其他用例占用'
                    f'（等待 {wait_seconds}s 超时），本轮不播放',
                    task_id=task_id,
                )
                self._release_playback_device_locks(locks)
                return None
            locks.append(lock)
        return locks

    @staticmethod
    def _release_playback_device_locks(locks):
        for lock in locks or ():
            try:
                lock.release()
            except Exception:
                pass

    def _play_round_body(self, round_config, task_id,
                         case_config=None, test_case_id=None, round_number=None,
                         audio_local_paths=None):
        """
        播放一轮 E2E 测试音频（主讲人 + 噪声 + 干扰人）。

        Args:
            round_config: 本轮配置 dict，包含 audios / backgroundNoise / interferers / algorithmParams
            task_id: 任务ID
            case_config: 用例全局配置（用于 fallback 噪声配置）
            test_case_id: 测试用例关联ID
            round_number: 本轮轮次号（从1开始），用于日志区分不同轮次
            audio_local_paths: 准备阶段预下载+重采样的嵌套映射
                {audio_id: {target_rate: local_path, "original": local_path}}，
                有映射时按设备 target_rate 取本地文件，不再查 OSS。

        Returns:
            dict: {'audio_timelines': [...], 'playback_result': ...}
            失败返回 None
        """
        round_tag = f'R{round_number}' if round_number else 'R?'

        if not round_config:
            self._log('WARNING', f'[play_round {round_tag}] round_config is empty', task_id=task_id)
            return None

        try:
            # 1. 解析本轮音频配置
            audios = round_config.get('audios', [])
            dry_audios_info = resolve_dry_audios(audios, round_config)
            if not dry_audios_info:
                self._log('WARNING', f'[play_round {round_tag}] no valid dry audios', task_id=task_id)
                return None

            # 2. 解析噪声配置
            # 存在有效的全局背景噪声时，轮次级背景噪声不播放（由 start_background_noise 跨轮次持续播放）
            if self.has_background_noise(case_config):
                noise_audio_info, noise_devices = None, []
                self._log('DEBUG',
                          f'[play_round {round_tag}] 全局背景噪声已启动，跳过轮次级背景噪声',
                          task_id=task_id)
            else:
                noise_audio_info, noise_devices = build_noise_info(round_config, case_config)

            # 3. 构建主讲人 audio_to_play 配置
            #    playback_device_id 指向 PlaybackDevice 表，build_dry_configs 内部从 DB 加载
            #    offline_devices 收集匹配不到的设备，避免静默播放到无关设备（映射器）
            offline_devices = []
            dry_configs, playback_devices_map = build_dry_configs(
                dry_audios_info, self.audio_service, task_id=task_id,
                audio_local_paths=audio_local_paths,
                offline_devices=offline_devices,
            )
            if not dry_configs:
                if offline_devices:
                    raise PlaybackDeviceOfflineError(
                        format_offline_devices_message(offline_devices))
                self._log('WARNING', f'[play_round {round_tag}] no dry configs built', task_id=task_id)
                return None

            # 4. 构建噪声 audio_to_play 配置
            noise_configs = build_noise_play_configs(
                noise_audio_info, noise_devices, self.audio_service,
                audio_local_paths=audio_local_paths,
                task_id=task_id,
                offline_devices=offline_devices,
            )

            # 5. 构建干扰人 audio_to_play 配置（从 algorithmParams 读取）
            from audio_service.infrastructure.acl.algorithm_acl_repository import (
                AlgorithmACLRepositoryImpl,
            )
            _algo_acl = AlgorithmACLRepositoryImpl()
            round_algo_params = _algo_acl.normalize_algorithm_params(
                round_config.get('algorithm_params', [])
            )
            interferers = round_algo_params.get('interferers', [])
            interferer_configs = build_interferer_configs(
                task_id, interferers, self.audio_service,
                audio_local_paths=audio_local_paths,
                offline_devices=offline_devices,
            )
            if offline_devices:
                raise PlaybackDeviceOfflineError(
                    format_offline_devices_message(offline_devices))

            # 5.1 跳过与全局背景噪声使用相同设备的干扰人音频
            # 同一设备无法同时打开两个 PortAudio 输出流，会导致 dev_lock 死锁
            bg_noise_devices = self._get_background_noise_device_indices(task_id)
            if bg_noise_devices and interferer_configs:
                original_count = len(interferer_configs)
                interferer_configs = [
                    c for c in interferer_configs
                    if c.get('device_index') not in bg_noise_devices
                ]
                skipped = original_count - len(interferer_configs)
                if skipped > 0:
                    self._log('WARNING',
                              f'[play_round {round_tag}] 跳过 {skipped} 个与全局背景噪声设备冲突的干扰人音频 '
                              f'(bg_devices={bg_noise_devices})',
                              task_id=task_id)

            # 6. 构建时间轴（主讲人 + speaker 感知）
            app = self._get_flask_app()
            speakers_map = build_speakers_map_from_dry_audios(dry_audios_info, app=app)
            overlap_rate = extract_overlap_rate(case_config)
            overlap_time = extract_overlap_time(case_config)
            audio_timelines = build_audio_timelines(
                dry_audios_info, overlap_rate, overlap_time, speakers_map
            )

            # 7. 合并三类音频为统一 audio_to_play 列表
            audio_to_play = []
            audio_to_play.extend(noise_configs)
            audio_to_play.extend(dry_configs)
            audio_to_play.extend(interferer_configs)

            # 主讲人时间轴之外的播放源也要记录，供设备侧按实际播放窗口切分。
            audio_timelines.extend(self._build_auxiliary_audio_timelines(
                noise_configs, interferer_configs, audio_timelines
            ))

            if not audio_to_play:
                self._log('WARNING', f'[play_round {round_tag}] no audio to play', task_id=task_id)
                return None

            self._log(
                'DEBUG',
                f'[play_round {round_tag}] dry={len(dry_configs)}, noise={len(noise_configs)}, '
                f'interferer={len(interferer_configs)}, total={len(audio_to_play)}',
                task_id=task_id,
            )

            # 8. 执行播放（同步等待，干声结束后停噪声）
            threads, playback_started_events, playback_finished_events = self.audio_service.play_overlap(
                task_id=task_id,
                audio_configs=audio_to_play,
                overlap_time=overlap_time,
                overlap_rate=overlap_rate,
                offset=0,
                loop=False,
                speakers_map=speakers_map,
                app=app,
            )

            total_duration = max((t.get('end', 0) for t in audio_timelines), default=0)
            actual_play_time = None
            actual_end_time = None
            if threads and total_duration > 0:
                # 等待音频真正开始播放（重采样等准备工作完成后）
                for evt in playback_started_events:
                    evt.wait(timeout=60)
                actual_play_time = time.time()
                self._log(
                    'DEBUG',
                    f'[play_round {round_tag}] waiting {total_duration}s for dry audio to finish',
                    task_id=task_id,
                )
                # INT-308 停止传播：等待拆片可中断——任务停止（stop_task_audio 置位
                # 各设备 stop_event，驱动流关闭 → future 提前 done）时立即收口，
                # 不再睡满理论时长（整轮音频时长为 E2E 链路最长同步阻塞点）
                self._wait_playback_completion(task_id, total_duration)
                self.audio_service.stop_task_audio(task_id, player_type='device_*')
                # 等待所有设备流真正关闭
                for evt in playback_finished_events:
                    evt.wait(timeout=10)
                actual_end_time = time.time()

            # 9. 给每条 timeline 加上 actual_play_time / actual_end_time（毫秒级时间戳）
            if actual_play_time is None:
                actual_play_time = time.time()
            if actual_end_time is None:
                actual_end_time = actual_play_time
            audio_delays = calculate_speaker_aware_audio_delays(
                audio_to_play, overlap_rate, overlap_time > 0, 0, overlap_time,
                speakers_map=speakers_map,
            )
            delay_map = {cfg.get('play_order', 0): d for cfg, d in audio_delays}

            for timeline in audio_timelines:
                config = timeline.get('config', {})
                is_auxiliary = config.get('type') in {'noise', 'interferer'}
                if is_auxiliary:
                    delay = 0 if config.get('is_noise') else max(float(config.get('delay') or 0), 0)
                    timeline['actual_play_time'] = actual_play_time + delay
                    timeline['actual_end_time'] = (
                        actual_end_time if config.get('is_noise')
                        else timeline['actual_play_time'] + max(float(config.get('duration') or 0), 0)
                    )
                else:
                    play_order = config.get('play_order', 0)
                    timeline['actual_play_time'] = actual_play_time + delay_map.get(play_order, 0)
                    timeline['actual_end_time'] = actual_end_time
                # 毫秒级时间戳，供设备驱动用于时延统计
                timeline['playback_start_time_ms'] = int(round(
                    timeline['actual_play_time'] * 1000
                ))
                timeline['playback_end_time_ms'] = int(round(timeline['actual_end_time'] * 1000))

            return {
                'audio_timelines': audio_timelines,
                'playback_result': True,
            }

        except PlaybackDeviceOfflineError:
            # 设备离线必须原样上抛（servicer 转 success=False + message），
            # 不能落进兜底 except 变成“返回 None”被上层当作静默跳过。
            raise
        except Exception as e:
            self._log('ERROR', f'[play_round {round_tag}] failed: {e}', task_id=task_id)
            return None

    def play_mixed_audio(self, task_id, audio_path, playback_device_id,
                         duration_s=0.0, round_number=None):
        """播放离线混音成品文件到指定播放设备（speaker + offline 混音路径）。

        离线混音已把干声/噪声/干扰人与 SPL 增益烘焙进单个文件，本方法只负责
        按播放设备互斥锁 + 实时播放节奏把成品文件播出（阻塞至音频时长，可被
        任务停止打断），返回实际起播时间戳供执行器构建时间轴。
        """
        import wave
        from shared.infrastructure.storage import storage
        from audio_service.infrastructure.audio.playback_config_builder import (
            _get_playback_device_via_grpc,
        )

        if not playback_device_id:
            raise PlaybackDeviceOfflineError("离线混音播放缺少 playback_device_id")
        playback_device_id = int(playback_device_id)
        locks = self._acquire_playback_device_locks(
            task_id, [playback_device_id], round_number=round_number)
        if locks is None:
            raise PlaybackDeviceOfflineError(
                f"播放设备 {playback_device_id} 正被其他用例占用")
        try:
            dev_obj = _get_playback_device_via_grpc(playback_device_id)
            if not dev_obj:
                raise PlaybackDeviceOfflineError(
                    f"播放设备不存在: id={playback_device_id}")

            def _get(obj, key, default=None):
                if isinstance(obj, dict):
                    return obj.get(key, default)
                return getattr(obj, key, default)

            dev_unique_id = _get(dev_obj, 'device_unique_id')
            channel_index = _get(dev_obj, 'channel_index', 0) or 0
            device_index = (
                self.audio_service.get_device_index(dev_unique_id)
                if dev_unique_id else None
            )
            if device_index is None:
                raise PlaybackDeviceOfflineError(
                    f"播放设备离线: {dev_unique_id}（系统中未枚举到）")

            if not audio_path:
                raise PlaybackDeviceOfflineError("离线混音文件路径为空")
            if str(audio_path).startswith(('oss://', 'local://')):
                local_path = storage.load_file(str(audio_path))
            else:
                local_path = str(audio_path)

            total_duration = float(duration_s or 0.0)
            if total_duration <= 0:
                try:
                    with wave.open(local_path, 'rb') as wf:
                        total_duration = wf.getnframes() / wf.getframerate()
                except Exception:
                    total_duration = 0.0

            audio_config = {
                'file': local_path,
                'device_index': device_index,
                'channel': channel_index,
                'gain': 1.0,
                'delay': 0,
                'is_noise': False,
                'loop': False,
                'type': 'dry',
                'play_order': 0,
            }
            threads, playback_started_events, playback_finished_events = \
                self.audio_service.play_overlap(
                    task_id=task_id,
                    audio_configs=[audio_config],
                    overlap_time=0,
                    overlap_rate=0,
                    offset=0,
                    loop=False,
                )
            for evt in playback_started_events:
                evt.wait(timeout=60)
            start_time = time.time()
            if total_duration > 0:
                self._wait_playback_completion(task_id, total_duration)
            self.audio_service.stop_task_audio(task_id, player_type='device_*')
            for evt in playback_finished_events:
                evt.wait(timeout=10)
            return {
                'start_time': start_time,
                'duration_s': total_duration,
                'playback_result': True,
            }
        finally:
            self._release_playback_device_locks(locks)

    def start_background_noise(self, case_config, task_id):
        """启动用例级全局背景噪声（跨所有轮次持续播放）。

        在 _prepare_rounds 之后、_run_rounds_loop 之前调用。
        仅当 case_config.background_noise 有效（含音频和设备）时启动。
        使用独立 player_type 注册到 audio_service，与轮次内播放隔离，
        轮次结束时 stop_task_audio 不会影响全局背景噪声。

        Args:
            case_config: 用例全局配置 dict，含 background_noise
            task_id: 任务ID

        Returns:
            True: 已启动 / 无需启动
            False: 启动失败
        """
        if not case_config:
            return True
        case_bg = case_config.get('background_noise')
        if not case_bg:
            return True

        # 复用 build_noise_info 的解析逻辑：传入空 round_config，强制取 case 级
        noise_audio_info, noise_devices = build_noise_info({}, case_config)
        if not noise_audio_info or not noise_devices:
            self._log('WARNING',
                      '全局背景噪声配置无效或缺少音频/设备，跳过启动',
                      task_id=task_id)
            return True

        noise_configs = build_noise_play_configs(
            noise_audio_info, noise_devices, self.audio_service
        )
        if not noise_configs:
            self._log('WARNING', '全局背景噪声配置构建失败，跳过启动', task_id=task_id)
            return True

        # 预登记打点记录，start_ms 在真正开始播放后补记（重复调用不覆盖）
        task_id_key = str(task_id)
        bg_audio_id = (
            case_bg.get('audio_id') or case_bg.get('audio') or case_bg.get('audio_name')
        )
        self._bg_noise_timestamps.setdefault(task_id_key, {
            'audio_id': bg_audio_id, 'start_ms': None, 'end_ms': None,
        })

        try:
            # 用独立 player_type 注册，避免被 stop_task_audio(task_id) 无差别清空
            for cfg in noise_configs:
                cfg['loop'] = True
                cfg['is_noise'] = True
                cfg['type'] = 'noise'

            self._log('INFO',
                      f'启动全局背景噪声: devices={len(noise_devices)}, configs={len(noise_configs)}',
                      task_id=task_id)

            # 直接提交到线程池，不走 play_overlap（play_overlap 要求至少 1 个干声）
            pool = self.audio_service._get_audio_pool()
            task_id_key = str(task_id)
            if task_id_key not in self.audio_service.active_players:
                self.audio_service.active_players[task_id_key] = {}

            # 按设备分组：同一设备的多个 channel 合并为一个 play_multi 调用
            # PortAudio 不允许同一设备同时打开多个输出流，必须合并
            from collections import defaultdict
            device_configs_map = defaultdict(list)
            for cfg in noise_configs:
                device_configs_map[cfg['device_index']].append((cfg, 0))

            for device_index, audio_list_with_delays in device_configs_map.items():
                stop_event = threading.Event()
                playback_started_event = threading.Event()
                # INT-593 量化采集：提交时刻 + 线程池队列深度打点
                submit_t0 = time.monotonic()
                q_depth = self.audio_service.audio_pool_queue_depth()
                log_and_emit('DEBUG', 'playback_orchestrator',
                             f"[bg_noise] submit device={device_index}, "
                             f"audio_pool_queue_depth={q_depth}", category='audio')
                future = pool.submit(
                    self.audio_service._play_device_audios,
                    device_index,
                    audio_list_with_delays,
                    0, 0, True, stop_event, False, None,
                    playback_started_event, None,
                    submit_t0,
                )
                player_key = f'{self._bg_noise_player_type}_{device_index}'
                self.audio_service.active_players[task_id_key][player_key] = {
                    "future": future,
                    "stop_event": stop_event,
                    "playback_started_event": playback_started_event,
                    "playback_finished_event": None,
                }

            # 等待真正开始播放（每个设备一个事件）
            for device_index in device_configs_map:
                player_key = f'{self._bg_noise_player_type}_{device_index}'
                evt = self.audio_service.active_players[task_id_key].get(player_key, {}).get('playback_started_event')
                if evt:
                    evt.wait(timeout=60)

            # 打点：真正开始播放的毫秒时间戳（首次启动才记录，重复调用不覆盖）
            record = self._bg_noise_timestamps.get(task_id_key)
            if record and record.get('start_ms') is None:
                record['start_ms'] = int(time.time() * 1000)

            self._log('INFO', '全局背景噪声已启动', task_id=task_id)
            return True
        except Exception as e:
            self._log('ERROR', f'启动全局背景噪声失败: {e}', task_id=task_id)
            return False

    def _get_background_noise_device_indices(self, task_id):
        """获取全局背景噪声占用的设备索引集合"""
        task_id_key = str(task_id)
        players = self.audio_service.active_players.get(task_id_key, {})
        devices = set()
        for k, v in players.items():
            if k.startswith(self._bg_noise_player_type):
                # player_key 格式: global_noise_<device_index>
                parts = k.rsplit('_', 1)
                if len(parts) == 2:
                    try:
                        devices.add(int(parts[1]))
                    except ValueError:
                        pass
        return devices

    def stop_background_noise(self, task_id):
        """停止用例级全局背景噪声。

        在 _finalize_rounds 之后或 finally 中调用。
        仅停止 self._bg_noise_player_type 注册的 player，不影响其他播放。

        Returns:
            dict: {'audio_id', 'start_ms', 'end_ms'} 最终时间戳（毫秒），未启动返回 None
        """
        task_id_key = str(task_id)
        players = self.audio_service.active_players.get(task_id_key, {})
        keys_to_stop = [k for k in players if k.startswith(self._bg_noise_player_type)]
        if not keys_to_stop:
            return None
        # 打点：发出停止信号前的毫秒时间戳
        record = self._bg_noise_timestamps.get(task_id_key)
        if record and record.get('end_ms') is None:
            record['end_ms'] = int(time.time() * 1000)
        for k in keys_to_stop:
            stop_event = players[k].get('stop_event')
            if stop_event:
                stop_event.set()
            players.pop(k, None)
        self._log('INFO', '全局背景噪声已停止', task_id=task_id)
        # 清理账本条目（避免每个任务一个 dict 常驻导致内存增长），返回完整记录供调用方上报
        return self._bg_noise_timestamps.pop(task_id_key, None)

    def get_background_noise_timestamps(self, task_id):
        """获取全局背景噪声启停时间戳（毫秒）。

        Returns:
            None: 未启动
            dict: {'audio_id': ..., 'start_ms': 毫秒, 'end_ms': 毫秒或 None（播放中）}
        """
        return self._bg_noise_timestamps.get(str(task_id))

    def has_background_noise(self, case_config):
        """判断 case_config 是否配置了有效的全局背景噪声。

        供 play_round 决定是否跳过轮次级背景噪声使用。
        """
        if not case_config:
            return False
        case_bg = case_config.get('background_noise')
        if not case_bg:
            return False
        # 只判断配置是否存在，不查库（查库由 start_background_noise 负责）
        audio_id = case_bg.get('audio_id')
        audio_name = case_bg.get('audio') or case_bg.get('audio_name')
        device_ids = case_bg.get('device_ids') or []
        device_names = (
            case_bg.get('playback_device_names')
            or case_bg.get('device_names')
            or []
        )
        if not device_names:
            single = case_bg.get('playback_device_name') or case_bg.get('device_name')
            if single:
                device_names = [single]
        return bool((audio_id or audio_name) and (device_ids or device_names))

    def preview(self, audio_configs, case_config, task_id,
                offset=0, overlap_rate=0, overlap_time=0,
                testcase_id=None, testcase_name=None):
        """
        用例预览播放（testcase_controller 调用）。

        Args:
            audio_configs: 音频配置列表 [{'audio_id': xxx, 'playback_device_id': xxx}, ...]
            case_config: 用例配置
            task_id: 预览任务ID
            offset: 播放起始偏移（秒）
            overlap_rate: 重叠率
            overlap_time: 重叠时间（秒）
            testcase_id: 用例ID（UUID，INT-782#2 返工：预览写侧携带用例上下文）
            testcase_name: 用例名称快照

        Returns:
            dict: {'audio_timelines': [...], 'total_duration': float}
        """
        dry_audios_info = []
        playback_devices_map = {}
        try:
            # 1. 解析干声/噪声
            dry_audios_info, noise_audio_info, dry_devices, noise_devices = (
                prepare_preview_playback_info(audio_configs, case_config)
            )
            if not dry_audios_info:
                self._log('WARNING', 'preview: no valid dry audios', task_id=task_id)
                return None

            # 2. 构建主讲人配置
            dry_configs, playback_devices_map = build_dry_configs(
                dry_audios_info, self.audio_service, task_id=task_id
            )

            # 3. 构建噪声配置
            noise_configs = build_noise_play_configs(
                noise_audio_info, noise_devices, self.audio_service
            )

            # 4. 时间轴
            app = self._get_flask_app()
            speakers_map = build_speakers_map_from_dry_audios(dry_audios_info, app=app)
            audio_timelines = build_audio_timelines(
                dry_audios_info, overlap_rate, overlap_time, speakers_map
            )

            # 5. 主讲人按 offset 切分
            offset_configs = get_audio_configs_for_offset(
                audio_timelines, offset, playback_devices_map,
                audio_service=self.audio_service, app=app,
            )

            audio_to_play = []
            # 噪声在预览场景也要循环
            for nc in noise_configs:
                nc['offset'] = offset
            audio_to_play.extend(noise_configs)
            audio_to_play.extend(offset_configs)

            # 预览同样返回噪声/干扰音频的时间戳明细。
            audio_timelines.extend(self._build_auxiliary_audio_timelines(
                noise_configs, [], audio_timelines
            ))

            if not audio_to_play:
                self._log('WARNING', 'preview: no audio to play', task_id=task_id)
                # 用例预览写侧：干声存在但无一可播放 → 全部 failed
                self._record_preview_playback_history(
                    dry_audios_info, playback_devices_map,
                    testcase_id=testcase_id, testcase_name=testcase_name,
                    scheduled_audio_ids=set(),
                )
                return None

            # 6. 播放（异步）
            threads, playback_started_events, playback_finished_events = self.audio_service.play_overlap(
                task_id=task_id,
                audio_configs=audio_to_play,
                overlap_time=overlap_time,
                overlap_rate=overlap_rate,
                offset=offset,
                loop=False,
                speakers_map=speakers_map,
                app=app,
            )

            total_duration = max((t.get('end', 0) for t in audio_timelines), default=0)

            # 7. timeline 加 actual_play_time（等待播放真正开始后再记录）
            for evt in playback_started_events:
                evt.wait(timeout=60)
            actual_play_time = time.time()
            # 预览场景为异步播放，不等待 finished；end_time 用 理论值估算
            actual_end_time = actual_play_time + total_duration
            audio_delays = calculate_speaker_aware_audio_delays(
                audio_to_play, overlap_rate, overlap_time > 0, offset, overlap_time,
                speakers_map=speakers_map,
            )
            delay_map = {cfg.get('play_order', 0): d for cfg, d in audio_delays}
            for timeline in audio_timelines:
                config = timeline.get('config', {})
                is_auxiliary = config.get('type') in {'noise', 'interferer'}
                if is_auxiliary:
                    delay = 0 if config.get('is_noise') else max(float(config.get('delay') or 0), 0)
                    timeline['actual_play_time'] = actual_play_time + delay
                    timeline['actual_end_time'] = (
                        actual_end_time if config.get('is_noise')
                        else timeline['actual_play_time'] + max(float(config.get('duration') or 0), 0)
                    )
                else:
                    play_order = config.get('play_order', 0)
                    timeline['actual_play_time'] = actual_play_time + delay_map.get(play_order, 0)
                    timeline['actual_end_time'] = actual_end_time
                timeline['playback_start_time_ms'] = int(round(
                    timeline['actual_play_time'] * 1000
                ))
                timeline['playback_end_time_ms'] = int(round(timeline['actual_end_time'] * 1000))

            # 用例预览写侧：实际安排播放的干声音频 → success（INT-782#2 返工）
            scheduled_audio_ids = {cfg.get('audio_id') for cfg in offset_configs}
            self._record_preview_playback_history(
                dry_audios_info, playback_devices_map,
                testcase_id=testcase_id, testcase_name=testcase_name,
                scheduled_audio_ids=scheduled_audio_ids,
            )

            return {
                'audio_timelines': audio_timelines,
                'total_duration': total_duration,
            }

        except Exception as e:
            self._log('ERROR', f'preview failed: {e}', task_id=task_id)
            # 用例预览写侧：预览异常 → 已解析的干声全部 failed（INT-782#2 返工）
            try:
                if dry_audios_info:
                    self._record_preview_playback_history(
                        dry_audios_info, playback_devices_map,
                        testcase_id=testcase_id, testcase_name=testcase_name,
                        scheduled_audio_ids=set(),
                    )
            except Exception:
                pass
            return None

    def _record_preview_playback_history(self, dry_audios_info, playback_devices_map,
                                         testcase_id=None, testcase_name=None,
                                         scheduled_audio_ids=None):
        """用例预览播放历史落库（INT-782#2 返工：testcase preview 写侧）。

        对每个尝试播放的干声音频落一条历史：已安排播放 → success，
        未安排（设备不可用/文件缺失/被 offset 跳过）→ failed。
        失败只记日志，不阻塞试听主流程。
        """
        from audio_service.infrastructure.acl.audio_metadata_acl import audio_metadata
        from shared.infrastructure.user_context import get_current_user_id
        scheduled_audio_ids = scheduled_audio_ids or set()
        user_id = get_current_user_id()
        try:
            for audio_config, audio_obj in dry_audios_info:
                audio_id = audio_config.get('audio_id')
                result = 'success' if audio_id in scheduled_audio_ids else 'failed'
                dev_id = audio_config.get('playback_device_id')
                # 兼容字符串/整数设备ID：先原样，再尝试归一化查询
                device_info = playback_devices_map.get(dev_id) or {}
                if not device_info and dev_id is not None:
                    try:
                        device_info = playback_devices_map.get(int(dev_id)) or {}
                    except (TypeError, ValueError):
                        pass
                audio_metadata.record_playback_history({
                    'audio_id': audio_id,
                    'testcase_id': testcase_id,
                    'testcase_name': testcase_name,
                    'device_id': str(dev_id) if dev_id is not None else '',
                    'device_name': device_info.get('name') or '未知设备',
                    'result': result,
                    'duration': getattr(audio_obj, 'duration', None),
                    'source': 'preview',
                    'user_id': user_id,
                })
        except Exception as e:
            self._log('ERROR', f"记录用例预览播放历史失败: {e}")

    @staticmethod
    def _build_auxiliary_audio_timelines(noise_configs, interferer_configs, dry_timelines):
        """为不参与主讲人交叠计算的播放源构建时间轴。"""
        dry_end = max((timeline.get('end', 0) for timeline in dry_timelines), default=0)
        timelines = []
        for config in [*(noise_configs or []), *(interferer_configs or [])]:
            duration = max(float(config.get('duration') or 0), 0)
            start = 0 if config.get('is_noise') else max(float(config.get('delay') or 0), 0)
            end = dry_end if config.get('is_noise') else start + duration
            timelines.append({
                'config': config,
                'audio': None,
                'file': config.get('file'),
                'start': start,
                'end': end,
                'timeline_duration': duration,
                'is_noise': bool(config.get('is_noise')),
            })
        return timelines

    def play_voiceprint(self, vp_config, task_id):
        """
        播放声纹注册音频并等待注册完成。

        Args:
            vp_config: 声纹配置 dict，扁平结构:
                {enabled, audio_id, playback_device_id, spl, wait_time}
            task_id: 任务ID

        Returns:
            True: 注册成功 / 不需要注册
            False: 注册失败
        """
        if not vp_config or not vp_config.get('enabled'):
            return True

        from audio_service.infrastructure.acl.audio_metadata_acl import audio_metadata
        from audio_service.infrastructure.audio.playback_config_builder import _get_playback_device_via_grpc

        audio_id = vp_config.get('audio_id')
        playback_dev_id = vp_config.get('playback_device_id')
        spl = vp_config.get('spl', 70.0)
        wait_time_sec = float(vp_config.get('wait_time', 5.0))

        if not audio_id or not playback_dev_id:
            self._log('WARNING',
                      '声纹注册配置不完整 (缺少 audio_id 或 playback_device_id)，跳过',
                      task_id=task_id)
            return True

        # 通过 gRPC 从 device_service 获取 PlaybackDevice 数据
        dev_obj = _get_playback_device_via_grpc(playback_dev_id)
        if not dev_obj:
            self._log('ERROR',
                      f'声纹注册播放设备 (id={playback_dev_id}) 未找到',
                      task_id=task_id)
            return False

        try:
            audio_obj = audio_metadata.get_audio(audio_id)
        except Exception:
            audio_obj = None

        if not audio_obj or not audio_obj.file_path:
            self._log('ERROR',
                      f'声纹注册音频 (id={audio_id}) 不存在或无文件路径',
                      task_id=task_id)
            return False

        try:
            device_unique_id = dev_obj.get('device_unique_id')
            channel_index = dev_obj.get('channel_index', 0)
            spl_mapping_id = dev_obj.get('current_spl_mapping_id')
            device_index = (
                self.audio_service.get_device_index(device_unique_id) if device_unique_id else 0
            )
            if device_index is None:
                self._log('ERROR',
                          f'声纹注册: 无法获取设备索引 (unique_id={device_unique_id})',
                          task_id=task_id)
                return False

            gain = resolve_spl_gain(spl_mapping_id, spl)

            audio_config = {
                'file': audio_obj.file_path,
                'device_index': device_index,
                'channel': channel_index,
                'gain': gain,
                'delay': 0,
                'is_noise': False,
                'loop': False,
                'type': 'dry',
            }

            self._log('INFO',
                      f'开始声纹注册: 播放 {audio_obj.name or audio_obj.file_path} '
                      f'(spl={spl}, gain={gain:.3f})',
                      task_id=task_id)

            _, playback_started_events, _ = self.audio_service.play_overlap(
                task_id=task_id,
                audio_configs=[audio_config],
                overlap_time=0,
                overlap_rate=0,
                offset=0,
                loop=False,
            )

            # 等待音频真正开始播放后再开始计时
            for evt in playback_started_events:
                evt.wait(timeout=60)

            self._log('INFO',
                      f'声纹注册等待 {wait_time_sec}s',
                      task_id=task_id)
            # INT-308 停止传播：等待拆片可中断——任务停止时声纹注册不再睡满 wait_time
            self._wait_registration_settle(task_id, wait_time_sec)

            self._log('INFO', '声纹注册完成', task_id=task_id)
            return True

        except Exception as e:
            self._log('ERROR', f'声纹注册失败: {e}', task_id=task_id)
            return False

    # ------------------------------------------------------------------ #
    #                        内部：工具方法                                 #
    # ------------------------------------------------------------------ #

    def _wait_playback_completion(self, task_id, total_duration, poll_interval=0.5):
        """等待轮次播放完成，可被任务停止中断（INT-308 停止传播）。

        每 poll_interval 检查一次该任务 device_* 播放是否已全部提前结束：
        stop_task_audio 置位设备 stop_event 后驱动流关闭 → future done，
        据此判定播放被停止，立即返回（不再睡满理论时长）。
        播放自然结束时 future 同样全部 done，直接提前返回，行为等价。
        任务停止中断对所有播放模式生效（含循环播放）——上方 _is_task_stopped
        检查读 Redis 停止标志位，每拍感知，≤poll_interval 中断；
        循环播放仅「播放提前结束」检测不可用（future 在
        stop_task_audio('device_*') 前不 done），自然完成按理论时长收口，
        与原行为一致（INT-332 核验偏差#1 口径澄清：退化仅指自然完成检测）。
        """
        task_key = str(task_id)
        deadline = time.time() + total_duration
        while time.time() < deadline:
            if self._is_task_stopped(task_id):
                self._log('DEBUG', f'[playback interrupted by task stop] task={task_key}',
                          task_id=task_id)
                return
            players = self.audio_service.active_players.get(task_key) or {}
            device_futures = [
                v.get('future') for k, v in players.items()
                if k.startswith('device_') and v.get('future') is not None
            ]
            if device_futures and all(f.done() for f in device_futures):
                self._log('DEBUG', f'[playback finished early] task={task_key}',
                          task_id=task_id)
                return
            time.sleep(poll_interval)

    def _wait_registration_settle(self, task_id, wait_time_sec, poll_interval=0.5):
        """声纹注册等待：拆片可中断（INT-308）。

        与 _wait_playback_completion 不同：声纹 wait_time 是注册窗口（设计上
        长于音频时长），不能以「播放提前结束」为中断依据，只认任务停止信号。
        """
        deadline = time.time() + wait_time_sec
        while time.time() < deadline:
            if self._is_task_stopped(task_id):
                self._log('DEBUG', f'[voiceprint wait interrupted by task stop] task={task_id}',
                          task_id=task_id)
                return
            time.sleep(poll_interval)

    @staticmethod
    def _is_task_stopped(task_id):
        """查询分布式任务停止标志（Redis 不可用时返回 False，不阻塞播放主链）"""
        try:
            from shared.utils import distributed_coordinator as dc
            return dc.is_task_stopped(task_id)
        except Exception:
            return False

    def _get_flask_app(self):
        return None

    # 委托方法，保持向后兼容
    def _find_device_obj(self, device_id, devices):
        return find_device_obj(device_id, devices)

    def _resolve_spl_gain(self, spl_mapping_id, target_spl):
        return resolve_spl_gain(spl_mapping_id, target_spl, app=self._get_flask_app())

    def _extract_overlap_rate(self, case_config):
        return extract_overlap_rate(case_config)

    def _extract_overlap_time(self, case_config):
        return extract_overlap_time(case_config)

    def _log(self, level, content, task_id=None, **kwargs):
        log_not_emit(level, 'playback_orchestrator', content, task_id=task_id, category='audio')


# 模块级单例
playback_orchestrator = PlaybackOrchestrator()
