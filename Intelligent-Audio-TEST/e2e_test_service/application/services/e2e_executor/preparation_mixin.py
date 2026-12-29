import time

# 跨服务调用：通过 ACL 仓储访问 device_service / audio_service / playback_service / algorithm_service
from e2e_test_service.infrastructure.acl import (
    AlgorithmAclRepositoryImpl,
    AudioAclRepositoryImpl,
    DeviceAclRepositoryImpl,
    PlaybackAclRepositoryImpl,
)
from e2e_test_service.application.services.e2e_executor.lab_playback_binding import (
    PLAYBACK_DEVICE_ID_KEY,
    PLAYBACK_SPEAKER_GROUP_ID_KEY,
    LabPlaybackBindingError,
)
from shared.utils.status_constants import (
    RESULT_TYPE_E2E,
    RESULT_TYPE_FINAL,
    ExecutionStatus,
    TaskCaseStatus,
)


class PreparationMixin:
    """阶段一：循环前准备 —— 设备准备 + 音频预下载 + 声纹注册 + 预创建 TestResult"""

    def _prepare_rounds(self, task_id, tc_rel_id, data, case_config, algorithm_type,
                        case_field_values, rounds, test_case_id, device_id=None,
                        device_ids=None):
        """设备准备 + 声纹注册 + 预创建 TestResult。

        返回 (device_info_list, result_ids)；result_ids 为 {device_id: result_id}。
        组执行时每台设备预创建一条 TestResult——评估侧按路由行
        （results_by_device[row.device_id]）逐行取结果，缺行会卡住评估收口。
        """
        # 设备准备：只准备当前路由行绑定的设备（device_id=None 时按任务全部设备）；
        # 组执行时按 device_ids 准备组内全部设备（一次播放驱动全部设备）
        device_result = self._device_manager.get_device_info(
            task_id, case_config, device_id=device_id, device_ids=device_ids,
            algorithm_type=algorithm_type)
        if not device_result['success']:
            error_msg = f"设备信息获取失败: {device_result.get('error')}"
            self._log(level='ERROR', content=error_msg, task_id=task_id, test_case_id=test_case_id)
            self._update_tc_rel_status(tc_rel_id, task_id=task_id, execution_status=ExecutionStatus.FAILED, status=TaskCaseStatus.FAILED, error_message=error_msg)
            raise RuntimeError(error_msg)

        device_info_list = device_result['data']['device_info_list']

        # 播放设备按实验室换绑：被测设备与播放设备必须同实验室。
        # 必须在音频预下载之前完成——重采样按换绑后设备的采样率进行。
        # device_feed（混音灌设备）不经音箱，无需播放设备与实验室换绑。
        if not self._is_device_feed():
            self._bind_lab_playback_devices(task_id, test_case_id, case_config, device_info_list)

        # 通过 ACL 仓储注册任务设备
        DeviceAclRepositoryImpl().register_task_devices(task_id, device_info_list)

        # 首轮自定义参数一并透传给 initialize（pcm_app、record_mode 等驱动级参数）
        # 首轮 round 级执行控制字段（record_mode/is_interruption 等）同样透传，
        # 保证"仅配置在 config.rounds[] 结构字段"时首轮 initialize 也能拿到
        _first_round = rounds[0] if rounds else {}
        first_round_params = {
            **self._extract_exec_control_params(_first_round if isinstance(_first_round, dict) else {}),
            **AlgorithmAclRepositoryImpl.normalize_algorithm_params(data.get('case_algorithm_params') or {}),
        }

        for info in device_info_list:
            if info.get("driver"):
                info["driver"].set_task_id(task_id)
                info["driver"].set_test_case_id(test_case_id)
                info["driver"].set_device_id(info["device_id"])

        self._device_manager.initialize_devices(
            device_info_list, task_id, test_case_id=test_case_id,
            algorithm_type=algorithm_type, round_algo_params=first_round_params
        )

        # 初始化完成后检查停止/暂停信号（停止时设备由 task_service stop 分支统一清理）
        self._handle_control(task_id)

        # 音频预下载：遍历所有 rounds，把 audio_id 对应的 OSS 文件提前下载到本地
        # 离线混音（device_feed 或 speaker+offline）按 audio 表 file_path 经 storage 直接读取，
        # 无需按播放设备重采样
        if not self._is_device_feed() and not self._is_offline_mix():
            self._prepare_audio_files(task_id, rounds, test_case_id, case_config)

        # 音频预下载完成后检查停止/暂停信号（预下载+重采样耗时较长）
        self._handle_control(task_id)

        # 预创建 TestResult（组执行：每台设备一条，评估按路由行逐行取结果）
        # INT-296：任务级 UI 抓取层降级留痕（explicit_degrade 模式，initialize 阶段写入）
        base_result_data = {'multi_round': True, 'total_rounds': len(rounds)}
        degraded = self._device_manager.get_ui_capture_degraded() or []
        # 结果类型（INT-1510 列口径）：多轮 + 多轮评估维度 → 最终聚合结果 final，否则设备 E2E 结果 e2e
        has_final_results = (
            len(rounds) > 1
            and any(
                isinstance(d, dict) and d.get('round_scope') == 'multi'
                for d in ((case_config or {}).get('dimensions') or [])
            )
        )
        result_type = RESULT_TYPE_FINAL if has_final_results else RESULT_TYPE_E2E
        result_ids = {}
        for info in device_info_list:
            result_data = dict(base_result_data)
            # 降级留痕按设备过滤，避免把别的设备的降级原因写进本条结果
            degraded_for_device = [
                item for item in degraded
                if not info.get('device_name')
                or item.get('device_name') == info.get('device_name')
            ]
            if degraded_for_device:
                result_data['ui_capture_degraded'] = degraded_for_device
            result_ids[info.get('device_id')] = self._save_result(
                task_id=task_id,
                test_case_id=test_case_id,
                result_data=result_data,
                algo_result={'device_type': 'physical', 'algorithm_type': algorithm_type, 'total_rounds': len(rounds), 'rounds': [], 'aggregated': {}},
                algorithm_type=algorithm_type,
                device_id=info.get('device_id'),
                api_id=None,
                execution_status=ExecutionStatus.RUNNING,
                response_time=0,
                error_message=None,
                result_type=result_type,
            )
            self._log(
                level='DEBUG',
                content=(f"预先创建多轮 TestResult: device_id={info.get('device_id')}, "
                         f"result_id={result_ids[info.get('device_id')]}, total_rounds={len(rounds)}"),
                task_id=task_id, test_case_id=test_case_id,
            )

        return device_info_list, result_ids

    def _prepare_audio_files(self, task_id, rounds, test_case_id, case_config=None):
        """遍历所有 rounds，批量预下载并按设备采样率重采样，建立嵌套映射。

        通过 audio_service.PrepareAudios RPC 完成预下载+重采样，返回:
        {audio_id: {target_rate: local_path, "original": local_path}}

        覆盖范围：干声 audios[].audio_id、轮次噪声 background_noise.audio_id、
        全局噪声 case_config.background_noise.audio_id、
        干扰人 interferers[].audios[].audio_id、声纹 algorithmParams.voiceprint_audio_id。
        播放设备 ID 收集范围：干声 audios[].playback_device_id、
        噪声 background_noise.device_ids[]、干扰人 interferers[].device.id。
        """
        audio_ids = set()
        playback_device_ids = set()

        # 全局背景噪声（用例级，当轮次内未配置时回退使用）
        if case_config:
            global_bg = case_config.get('background_noise') or {}
            if global_bg.get('audio_id'):
                audio_ids.add(global_bg['audio_id'])
            for did in global_bg.get('device_ids', []) or []:
                if did:
                    playback_device_ids.add(did)

        for round_config in (rounds or []):
            if not isinstance(round_config, dict):
                continue
            # 干声
            for audio_cfg in round_config.get('audios', []) or []:
                aid = audio_cfg.get('audio_id')
                if aid:
                    audio_ids.add(aid)
                pid = audio_cfg.get('playback_device_id')
                if pid:
                    playback_device_ids.add(pid)
            # 轮次噪声
            bg = round_config.get('background_noise') or {}
            if bg.get('audio_id'):
                audio_ids.add(bg['audio_id'])
            for did in bg.get('device_ids', []) or []:
                if did:
                    playback_device_ids.add(did)
            # 干扰人
            for interferer in round_config.get('interferers', []) or []:
                # 嵌套结构：interferer.device.id
                dev_cfg = interferer.get('device')
                if dev_cfg and dev_cfg.get('id'):
                    playback_device_ids.add(dev_cfg['id'])
                # 扁平结构：interferer.playback_device_id
                _did = interferer.get('playback_device_id')
                if _did:
                    playback_device_ids.add(_did)
                for ia in interferer.get('audios', []) or []:
                    aid = ia.get('audio_id')
                    if aid:
                        audio_ids.add(aid)
            # 声纹
            algo_params = AlgorithmAclRepositoryImpl.normalize_algorithm_params(round_config.get('algorithm_params', []))
            vp_audio_id = algo_params.get('voiceprint_audio_id')
            if vp_audio_id:
                audio_ids.add(vp_audio_id)

        if not audio_ids:
            return

        self._log(
            level='INFO',
            content=f'开始预下载音频: {len(audio_ids)} 个, 播放设备 {len(playback_device_ids)} 个 '
                    f'(audio_ids={list(audio_ids)})',
            task_id=task_id, test_case_id=test_case_id,
        )

        result = AudioAclRepositoryImpl().prepare_audios(list(audio_ids), list(playback_device_ids))

        if not result:
            self._log(
                level='WARNING',
                content='音频预下载返回空结果，播放时将回退到 OSS 原始文件',
                task_id=task_id, test_case_id=test_case_id,
            )
            return

        # 存储嵌套映射 {audio_id: {target_rate: local_path, "original": local_path}}
        self._audio_local_paths.update(result)

        prepared_count = len(result)
        self._log(
            level='INFO',
            content=f'音频预下载完成: {prepared_count}/{len(audio_ids)} 成功',
            task_id=task_id, test_case_id=test_case_id,
        )

    def _register_voiceprint(self, task_id, tc_rel_id, round_algo_params, test_case_id,
                             device_info_list=None):
        """从本轮 algorithm_params 提取声纹配置并执行注册

        voiceprint 是单个对象 { audio_id, spl, playback_device_id/playback_speaker_group_id,
        voiceprint_wait_time }，存在即表示启用，不存在则未配置。
        关联逻辑音箱（playback_speaker_group_id）时按本轮执行实验室换成实体播放设备；
        兼容旧格式（5个拆分字段）。
        """
        vp_obj = round_algo_params.get('voiceprint')
        if vp_obj and isinstance(vp_obj, dict):
            voiceprint_config = {
                'enabled': True,
                'audio_id': vp_obj.get('audio_id'),
                'playback_device_id': self._voiceprint_playback_device(
                    vp_obj, device_info_list, task_id, test_case_id),
                'spl': vp_obj.get('spl', 70.0),
                'wait_time': vp_obj.get('voiceprint_wait_time', 5.0),
            }
        else:
            # 兼容旧格式（5个拆分字段）
            voiceprint_config = {
                'enabled': round_algo_params.get('voiceprint_enabled', False),
                'audio_id': round_algo_params.get('voiceprint_audio_id'),
                'playback_device_id': round_algo_params.get('voiceprint_playback_device_id'),
                'spl': round_algo_params.get('voiceprint_spl', 70.0),
                'wait_time': round_algo_params.get('voiceprint_wait_time', 5.0),
            }
        if voiceprint_config.get('enabled'):
            # device_feed：声纹音频同样混音灌入设备（不经音箱）
            if self._is_device_feed():
                ok = self._register_voiceprint_device_feed(
                    task_id, voiceprint_config, test_case_id, device_info_list or [])
                if not ok:
                    self._log(level='ERROR', content='设备灌音声纹注册失败，中止测试', task_id=task_id, test_case_id=test_case_id)
                    self._update_tc_rel_status(tc_rel_id, task_id=task_id, execution_status=ExecutionStatus.FAILED, status=TaskCaseStatus.FAILED, error_message='声纹注册失败')
                    raise RuntimeError('声纹注册失败')
                return
            # speaker + offline：声纹音频离线混音成文件后经音箱播放
            if self._is_offline_mix():
                ok = self._register_voiceprint_speaker_offline(
                    task_id, voiceprint_config, test_case_id, device_info_list or [])
                if not ok:
                    self._log(level='ERROR', content='离线混音声纹注册失败，中止测试', task_id=task_id, test_case_id=test_case_id)
                    self._update_tc_rel_status(tc_rel_id, task_id=task_id, execution_status=ExecutionStatus.FAILED, status=TaskCaseStatus.FAILED, error_message='声纹注册失败')
                    raise RuntimeError('声纹注册失败')
                return
            # 通过 ACL 仓储播放声纹
            if not PlaybackAclRepositoryImpl().play_voiceprint(voiceprint_config, task_id):
                self._log(level='ERROR', content='声纹注册失败，中止测试', task_id=task_id, test_case_id=test_case_id)
                self._update_tc_rel_status(tc_rel_id, task_id=task_id, execution_status=ExecutionStatus.FAILED, status=TaskCaseStatus.FAILED, error_message='声纹注册失败')
                raise RuntimeError('声纹注册失败')

    def _voiceprint_playback_device(self, vp_obj, device_info_list, task_id, test_case_id):
        """声纹播放设备：关联逻辑音箱时按执行实验室换成实体设备

        声纹配置存在 algorithm_params 独立列（不在 case_config），走不到
        `_bind_lab_playback_devices` 的统一换绑，故单独解析。
        """
        group_id = self._normalize_device_id(vp_obj.get(PLAYBACK_SPEAKER_GROUP_ID_KEY))
        if group_id is None:
            return vp_obj.get(PLAYBACK_DEVICE_ID_KEY)
        lab_id = self._resolve_execution_lab_id(device_info_list or [])
        device_id = self._playback_repo.resolve_speaker_group_device(group_id, lab_id)
        if device_id is None:
            raise LabPlaybackBindingError(
                f"声纹逻辑音箱 {group_id} 未配置实验室 {lab_id} 的播放设备，无法执行")
        return device_id
