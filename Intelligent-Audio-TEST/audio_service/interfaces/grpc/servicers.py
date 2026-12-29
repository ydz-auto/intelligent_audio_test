# -*- coding: utf-8 -*-
"""audio_service gRPC servicer 实现（interfaces 层）。

将 gRPC RPC 方法委托给 application / infrastructure 层：
- AudioServiceServicer        -> audio_engine
- PlaybackServiceServicer     -> playback_orchestrator
- AudioConfigServiceServicer  -> application/handlers (CQRS)

约定：
- 复杂参数通过 JSON string 传递，方法内 _loads 解析
- 返回结果通过 JSON string 封装到 data 字段
- 所有方法用 try/except 包裹，异常返回 success=False

说明：proto 已拆分为 audio_service_pb2。
"""

import grpc

from shared.proto import audio_service_pb2 as e2e_pb
from shared.proto import audio_service_pb2_grpc as e2e_grpc
from shared.utils.grpc_json import loads as _loads, dumps as _dumps


def _refresh_requested(context):
    """请求方是否要求重建设备快照（metadata: x-refresh-devices=1）"""
    try:
        for item in (context.invocation_metadata() if context else None) or ():
            if item.key == 'x-refresh-devices' and str(item.value).lower() in ('1', 'true'):
                return True
    except Exception:
        pass
    return False


# ==================== AudioServiceServicer ====================

class AudioServiceServicer(e2e_grpc.AudioServiceServicer):
    """音频服务 gRPC servicer，委托给 audio_service"""

    def __init__(self):
        self._audio_service = None

    @property
    def audio_service(self):
        if self._audio_service is None:
            from audio_service.infrastructure.audio.audio_engine import audio_service
            self._audio_service = audio_service
        return self._audio_service

    def PlayAudio(self, request, context=None):
        """播放音频

        loop=False（一次性播放，如提示音）时等待播放完成后返回，
        对齐 V9.7.10 play_prompt_audio 的 future.result() 语义；
        loop=True（循环播放，如校准测试音）无完成概念，异步提交后立即返回。
        """
        try:
            play_config = _loads(request.play_config, {})
            # audio_file_paths 契约为 JSON 路径列表；兼容早期直接传纯路径的调用方
            try:
                file_paths = _loads(request.audio_file_paths, [])
            except ValueError:
                file_paths = [request.audio_file_paths]
            if isinstance(file_paths, str):
                file_paths = [file_paths]
            file_path = file_paths[0] if file_paths else ''
            task_id = request.task_id or play_config.get('task_id', '0')
            device_index = play_config.get('device_index')
            channel_index = play_config.get('channel_index', 0)
            gain = play_config.get('gain', 1.0)
            loop = play_config.get('loop', False)
            player_type = play_config.get('player_type', 'dry')
            offset = play_config.get('offset', 0)

            future = self.audio_service.play_audio(
                task_id=task_id,
                file_path=file_path,
                device_index=device_index,
                channel_index=channel_index,
                gain=gain,
                loop=loop,
                player_type=player_type,
                offset=offset,
            )
            if not loop:
                # 一次性播放：等待播放完成，异常向上抛出由外层返回 success=False
                future.result()
            return e2e_pb.PlayAudioResponse(
                success=True,
                message="ok",
                data=_dumps({"task_id": str(task_id), "file": file_path}),
            )
        except Exception as e:
            return e2e_pb.PlayAudioResponse(success=False, message=str(e), data="")

    def StopAudio(self, request, context=None):
        """停止播放"""
        try:
            task_id = request.task_id
            self.audio_service.stop_task_audio(task_id)
            return e2e_pb.StopAudioResponse(success=True, message="ok", data=_dumps({"task_id": str(task_id)}))
        except Exception as e:
            return e2e_pb.StopAudioResponse(success=False, message=str(e), data="")

    def GetPlayStatus(self, request, context=None):
        """获取播放状态"""
        try:
            task_id = request.task_id
            active_players = getattr(self.audio_service, 'active_players', {})
            players_info = {}
            task_key = task_id
            if task_key not in active_players and task_id is not None:
                task_key = str(task_id)
            if task_key not in active_players and isinstance(task_id, str) and task_id.isdigit():
                int_key = int(task_id)
                if int_key in active_players:
                    task_key = int_key
            task_players = active_players.get(task_key, {})
            for p_type, info in task_players.items():
                players_info[p_type] = {
                    "running": not info.get("future").done() if info.get("future") else False,
                }
            return e2e_pb.GetPlayStatusResponse(
                success=True, message="ok", data=_dumps({"task_id": str(task_id), "players": players_info})
            )
        except Exception as e:
            return e2e_pb.GetPlayStatusResponse(success=False, message=str(e), data="")

    def GetAudioInfo(self, request, context=None):
        """获取音频文件信息"""
        try:
            file_path = request.audio_file_path
            from shared.audio_mix.timeline import get_audio_duration
            duration = get_audio_duration(file_path)
            import os
            file_size = os.path.getsize(file_path) if file_path and os.path.exists(file_path) else 0
            return e2e_pb.AudioInfoResponse(
                success=True, message="ok",
                data=_dumps({"file_path": file_path, "duration": duration, "file_size": file_size}),
            )
        except Exception as e:
            return e2e_pb.AudioInfoResponse(success=False, message=str(e), data="")

    def GetPhysicalDevices(self, request, context=None):
        """扫描所有物理输出设备

        调用方可通过 metadata `x-refresh-devices: 1` 要求先重建 PortAudio
        会话，用于感知运行期间的热插拔（扫描/状态检查/播放前重试）。
        """
        try:
            if _refresh_requested(context):
                self.audio_service.refresh_devices()
            devices = self.audio_service.get_all_physical_devices()
            return e2e_pb.GetPhysicalDevicesResponse(
                success=True, message="ok", data=_dumps(devices),
            )
        except Exception as e:
            return e2e_pb.GetPhysicalDevicesResponse(success=False, message=str(e), data="")

    def GetDeviceIndex(self, request, context=None):
        """根据唯一标识获取设备索引"""
        try:
            unique_id = request.unique_id
            device_index = self.audio_service.get_device_index(unique_id)
            return e2e_pb.GetDeviceIndexResponse(
                success=True, message="ok",
                data=_dumps({"device_index": device_index}),
            )
        except Exception as e:
            return e2e_pb.GetDeviceIndexResponse(success=False, message=str(e), data="")

    def StopAudioByPattern(self, request, context=None):
        """按模式停止音频播放"""
        try:
            self.audio_service.stop_task_audio_by_pattern(
                request.task_id_pattern,
                request.player_type_pattern,
            )
            return e2e_pb.StopAudioByPatternResponse(success=True, message="ok", data="")
        except Exception as e:
            return e2e_pb.StopAudioByPatternResponse(success=False, message=str(e), data="")

    def PrepareAudios(self, request, context=None):
        """预下载并按设备目标采样率重采样音频。

        请求 data JSON: {"audio_ids": [int], "playback_device_ids": [int|str]}
        返回 data JSON: {audio_id: {target_rate: local_path, "original": local_path}}
        """
        try:
            data = _loads(request.data, {})
            audio_ids = data.get('audio_ids', [])
            playback_device_ids = data.get('playback_device_ids', [])
            result = self.audio_service.prepare_audios(audio_ids, playback_device_ids)
            return e2e_pb.PrepareAudiosResponse(
                success=True, message="ok", data=_dumps(result),
            )
        except Exception as e:
            return e2e_pb.PrepareAudiosResponse(success=False, message=str(e), data="")

    def Shutdown(self, request, context=None):
        """优雅停止服务（INT-2086）。

        入口语义：停全部播放 → 等流关闭 → pa.terminate() → 停 gRPC server → 进程退出。
        停止脚本 stop_audio_service.cmd 先调本 RPC；服务端不支持（旧代码）或超时
        才回退 taskkill /F。此处只触发，不等待——shutdown 逻辑在 server 线程内执行，
        进程会在 wait_for_termination() 返回后自然退出。

        注意（INT-2086 审计 P1）：server 引用必须经实例 _grpc_server 传
        （start_grpc_server 挂到本实例上），不能靠 server.py 模块全局——生产
        runpy-as-`__main__` 启动下惰性 import server.py 拿到的是第二份拷贝，
        其模块全局 _server=None，仅读它会假成功不真停（停服被 taskkill 兜底架空）。
        """
        try:
            from audio_service.interfaces.grpc.server import initiate_graceful_shutdown
            initiate_graceful_shutdown(server=getattr(self, '_grpc_server', None))
            return e2e_pb.ShutdownResponse(
                success=True, message="graceful shutdown initiated", data="")
        except Exception as e:
            return e2e_pb.ShutdownResponse(success=False, message=str(e), data="")

    def MeasureSPL(self, request, context=None):
        """声压级测量"""
        try:
            measure_config = _loads(request.measure_config, {})
            from audio_service.infrastructure.audio.spl_service import spl_service
            mapping_id = measure_config.get('mapping_id')
            target_spl = measure_config.get('target_spl', 70.0)
            gain = 1.0
            if mapping_id is not None:
                gain = spl_service.spl_to_gain(mapping_id, target_spl)
            return e2e_pb.SPLResponse(
                success=True, message="ok",
                data=_dumps({"mapping_id": mapping_id, "target_spl": target_spl, "gain": gain}),
            )
        except Exception as e:
            return e2e_pb.SPLResponse(success=False, message=str(e), data="")

    def StartSPL(self, request, context=None):
        """开始 SPL 测量"""
        try:
            spl_config = _loads(request.spl_config, {})
            return e2e_pb.StartSPLResponse(
                success=True, message="ok",
                data=_dumps({"task_id": request.task_id, "config": spl_config, "started": True}),
            )
        except Exception as e:
            return e2e_pb.StartSPLResponse(success=False, message=str(e), data="")

    def StopSPL(self, request, context=None):
        """停止 SPL 测量"""
        try:
            return e2e_pb.StopSPLResponse(
                success=True, message="ok",
                data=_dumps({"task_id": request.task_id, "stopped": True}),
            )
        except Exception as e:
            return e2e_pb.StopSPLResponse(success=False, message=str(e), data="")


# ==================== PlaybackServiceServicer ====================

class PlaybackServiceServicer(e2e_grpc.PlaybackServiceServicer):
    """播放编排服务 gRPC servicer，委托给 playback_orchestrator"""

    def __init__(self):
        self._orchestrator = None

    @property
    def orchestrator(self):
        if self._orchestrator is None:
            from audio_service.infrastructure.audio.playback_orchestrator import playback_orchestrator
            self._orchestrator = playback_orchestrator
        return self._orchestrator

    def StartPlayback(self, request, context=None):
        """开始播放编排"""
        try:
            playback_config = _loads(request.playback_config, {})
            task_id = request.task_id
            mode = playback_config.get('mode', 'round')
            action = playback_config.get('action')

            # 基于 action 的分派（全局背景噪声启停）
            if action == 'start_background_noise':
                case_config = playback_config.get('case_config', {})
                result = self.orchestrator.start_background_noise(case_config, task_id)
                timestamps = self.orchestrator.get_background_noise_timestamps(task_id) or {}
                return e2e_pb.StartPlaybackResponse(
                    success=True, message="ok",
                    data=_dumps({"result": result, "action": action, "timestamps": timestamps}),
                )
            if action == 'stop_background_noise':
                timestamps = self.orchestrator.stop_background_noise(task_id) or {}
                return e2e_pb.StartPlaybackResponse(
                    success=True, message="ok",
                    data=_dumps({"result": True, "action": action, "timestamps": timestamps}),
                )
            if action == 'play_mixed_audio':
                result = self.orchestrator.play_mixed_audio(
                    task_id,
                    playback_config.get('audio_path'),
                    playback_config.get('playback_device_id'),
                    duration_s=playback_config.get('duration_s', 0.0),
                    round_number=playback_config.get('round_number'),
                )
                return e2e_pb.StartPlaybackResponse(
                    success=True, message="ok",
                    data=_dumps({"result": result, "action": action}),
                )

            if mode == 'preview':
                audio_configs = playback_config.get('audio_configs', [])
                case_config = playback_config.get('case_config', {})
                offset = playback_config.get('offset', 0)
                overlap_rate = playback_config.get('overlap_rate', 0)
                overlap_time = playback_config.get('overlap_time', 0)
                _kwargs = playback_config.get('kwargs', {})
                result = self.orchestrator.preview(
                    audio_configs, case_config, task_id,
                    offset=offset, overlap_rate=overlap_rate, overlap_time=overlap_time,
                    testcase_id=_kwargs.get('testcase_id'),
                    testcase_name=_kwargs.get('testcase_name'),
                )
            elif mode == 'voiceprint':
                vp_config = playback_config.get('vp_config', {})
                result = self.orchestrator.play_voiceprint(vp_config, task_id)
            else:
                round_config = playback_config.get('round_config', {})
                case_config = playback_config.get('case_config')
                test_case_id = playback_config.get('test_case_id')
                round_number = playback_config.get('round_number')
                audio_local_paths = playback_config.get('audio_local_paths', {})
                result = self.orchestrator.play_round(
                    round_config, task_id,
                    case_config=case_config,
                    test_case_id=test_case_id,
                    round_number=round_number,
                    audio_local_paths=audio_local_paths,
                )
            return e2e_pb.StartPlaybackResponse(
                success=True, message="ok",
                data=_dumps({"result": result, "mode": mode}),
            )
        except Exception as e:
            return e2e_pb.StartPlaybackResponse(success=False, message=str(e), data="")

    def StopPlayback(self, request, context=None):
        """停止播放编排"""
        try:
            from audio_service.infrastructure.audio.audio_engine import audio_service
            task_id = request.task_id
            audio_service.stop_task_audio(task_id)
            return e2e_pb.StopPlaybackResponse(
                success=True, message="ok", data=_dumps({"task_id": str(task_id), "stopped": True})
            )
        except Exception as e:
            return e2e_pb.StopPlaybackResponse(success=False, message=str(e), data="")


# ==================== AudioConfigServiceServicer ====================

class AudioConfigServiceServicer(e2e_grpc.AudioConfigServiceServicer):
    """音频配置 CRUD 服务 gRPC servicer，委托给 CQRS handler。

    遵循 DDD 分层：servicer（interfaces 层）只做协议适配，
    业务逻辑由 application/handlers 层处理。
    """

    def __init__(self):
        self._cmd_handler = None
        self._query_handler = None
        self._upload_handler = None

    @property
    def cmd_handler(self):
        if self._cmd_handler is None:
            from audio_service.application.handlers import audio_command_handler
            self._cmd_handler = audio_command_handler
        return self._cmd_handler

    @property
    def query_handler(self):
        if self._query_handler is None:
            from audio_service.application.handlers import audio_query_handler
            self._query_handler = audio_query_handler
        return self._query_handler

    @property
    def upload_handler(self):
        if self._upload_handler is None:
            from audio_service.application.handlers import audio_upload_handler
            self._upload_handler = audio_upload_handler
        return self._upload_handler

    def _wrap(self, result):
        """将 handler 返回的 dict 包装为 AudioConfigResponse"""
        return e2e_pb.AudioConfigResponse(
            success=result.get('success', False),
            message=result.get('message', ''),
            data=_dumps(result.get('data')),
        )

    # ---------- 写操作 ----------

    def UpdateAudioMetadata(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import UpdateAudioMetadataCommand
            result = self.cmd_handler.handle_update_metadata(
                UpdateAudioMetadataCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def UpdateAudioVisibility(self, request, context=None):
        """仅更新音频可见性（INT-464 跟随用例 gRPC 同步，内部通道）。"""
        try:
            from audio_service.application.commands import UpdateAudioVisibilityCommand
            result = self.cmd_handler.handle_update_audio_visibility(
                UpdateAudioVisibilityCommand(audio_id=request.audio_id,
                                             visibility=request.visibility)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def BatchUpdateAnnotations(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import BatchUpdateAnnotationsCommand
            result = self.cmd_handler.handle_batch_update_annotations(
                BatchUpdateAnnotationsCommand(data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def BatchActionAudios(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import BatchActionAudiosCommand
            result = self.cmd_handler.handle_batch_action(
                BatchActionAudiosCommand(data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def DeleteAudio(self, request, context=None):
        try:
            from audio_service.application.commands import DeleteAudioCommand
            result = self.cmd_handler.handle_delete(
                DeleteAudioCommand(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def UpdateAudioAlgorithms(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import UpdateAudioAlgorithmsCommand
            result = self.cmd_handler.handle_update_audio_algorithms(
                UpdateAudioAlgorithmsCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def BatchUpdateAudioAlgorithms(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import BatchUpdateAudioAlgorithmsCommand
            result = self.cmd_handler.handle_batch_update_audio_algorithms(
                BatchUpdateAudioAlgorithmsCommand(data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    # ---------- 读操作 ----------

    def GetAllAudioTags(self, request, context=None):
        try:
            from audio_service.application.queries import GetAllAudioTagsQuery
            result = self.query_handler.handle_get_all_tags(GetAllAudioTagsQuery())
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def ListAudios(self, request, context=None):
        try:
            params = _loads(request.data, {})
            from audio_service.application.queries import ListAudiosQuery
            result = self.query_handler.handle_list_audios(ListAudiosQuery(params=params))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudio(self, request, context=None):
        try:
            from audio_service.application.queries import GetAudioQuery
            result = self.query_handler.handle_get_audio(GetAudioQuery(audio_id=request.audio_id))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudiosByIds(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import GetAudiosByIdsQuery
            result = self.query_handler.handle_get_by_ids(GetAudiosByIdsQuery(ids=data.get('ids', [])))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudioByMD5(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import GetAudioByMD5Query
            result = self.query_handler.handle_get_by_md5(
                GetAudioByMD5Query(md5_list=data.get('md5_list', []))
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAllAudioIds(self, request, context=None):
        try:
            params = _loads(request.data, {})
            from audio_service.application.queries import GetAllAudioIdsQuery
            result = self.query_handler.handle_get_all_ids(GetAllAudioIdsQuery(params=params))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def StreamAudio(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import StreamAudioQuery
            result = self.query_handler.handle_stream_audio(
                StreamAudioQuery(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def StreamAudioByPath(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import StreamAudioByPathQuery
            result = self.query_handler.handle_stream_audio_by_path(StreamAudioByPathQuery(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudioAlgorithms(self, request, context=None):
        try:
            from audio_service.application.queries import GetAudioAlgorithmsQuery
            result = self.query_handler.handle_get_audio_algorithms(
                GetAudioAlgorithmsQuery(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudioFolderTree(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import GetAudioFolderTreeQuery
            result = self.query_handler.handle_get_folder_tree(GetAudioFolderTreeQuery(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetAudioSpeakers(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import GetAudioSpeakersQuery
            result = self.query_handler.handle_get_audio_speakers(
                GetAudioSpeakersQuery(audio_ids=data.get('audio_ids', []))
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetPlaybackHistory(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.queries import GetAudioPlaybackHistoryQuery
            result = self.query_handler.handle_get_playback_history(
                GetAudioPlaybackHistoryQuery(audio_id=request.audio_id, params=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def RecordPlaybackHistory(self, request, context=None):
        """回写播放/试听历史（执行机 agent → 服务器数据面，幂等键去重）"""
        try:
            data = _loads(request.data, {})
            data['idempotency_key'] = request.idempotency_key
            from shared.infrastructure.user_context import set_current_user_id, user_id_from_context
            user_id = data.get('user_id') or user_id_from_context(context)
            if user_id not in (None, ''):
                data['user_id'] = user_id
                set_current_user_id(user_id)
            result = self.cmd_handler.handle_record_playback_history(data)
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def ResolveAudioByName(self, request, context=None):
        """按 name/original_filename 精确解析音频（宿主播放配置回填）"""
        try:
            data = _loads(request.data, {})
            result = self.query_handler.handle_resolve_by_names(data.get('names') or [])
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    # ---------- 上传操作 ----------

    def PresignUpload(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import PresignUploadCommand
            result = self.upload_handler.handle_presign_upload(PresignUploadCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def PresignPart(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import PresignPartCommand
            result = self.upload_handler.handle_presign_part(PresignPartCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def CompleteDirectUpload(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import CompleteDirectUploadCommand
            result = self.upload_handler.handle_complete_direct_upload(CompleteDirectUploadCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def InitUploadTask(self, request, context=None):
        try:
            from audio_service.application.commands import InitUploadTaskCommand
            result = self.upload_handler.handle_init_upload_task(InitUploadTaskCommand(data={}))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def RegisterUploadFile(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import RegisterUploadFileCommand
            result = self.upload_handler.handle_register_upload_file(RegisterUploadFileCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def UploadChunk(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import UploadChunkCommand
            result = self.upload_handler.handle_upload_chunk(UploadChunkCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def MergeChunks(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import MergeChunksCommand
            result = self.upload_handler.handle_merge_chunks(MergeChunksCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def GetUploadProgress(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import GetUploadProgressCommand
            result = self.upload_handler.handle_get_upload_progress(GetUploadProgressCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def UrlImport(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import UrlImportCommand
            result = self.upload_handler.handle_url_import(UrlImportCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def RegisterAudioByBytes(self, request, context=None):
        """按字节登记音频（INT-2216：用例 ZIP 导入回导，md5 幂等）。

        data JSON: {name, format, size?, md5, content_b64, audio_type?, source_filename?}
        """
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import RegisterAudioByBytesCommand
            result = self.upload_handler.handle_register_audio_by_bytes(
                RegisterAudioByBytesCommand(data=data))
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    # ---------- 转换/预览操作 ----------

    def ConvertAudio(self, request, context=None):
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import ConvertAudioCommand
            result = self.cmd_handler.handle_convert_audio(
                ConvertAudioCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def PreviewAudio(self, request, context=None):
        try:
            # 试听历史需要归属到发起人：宿主 agent 从网关透传的 metadata 取 user_id
            from shared.infrastructure.user_context import set_current_user_id, user_id_from_context
            set_current_user_id(user_id_from_context(context))
            data = _loads(request.data, {})
            from audio_service.application.commands import PreviewAudioCommand
            result = self.cmd_handler.handle_preview_audio(
                PreviewAudioCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def StopPreviewAudio(self, request, context=None):
        try:
            from audio_service.application.commands import StopPreviewAudioCommand
            result = self.cmd_handler.handle_stop_preview_audio(
                StopPreviewAudioCommand(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def AnalyzeAudioFeatures(self, request, context=None):
        """音频特征分析（频谱/能量分布/时域特征，INT-820 §3.3.2）"""
        try:
            from audio_service.application.queries import AnalyzeAudioFeaturesQuery
            result = self.query_handler.handle_analyze_audio_features(
                AnalyzeAudioFeaturesQuery(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def AssessAudioQuality(self, request, context=None):
        """音频质量评估（信噪比/动态范围/频率响应/质量评分，INT-820 §3.3.2）"""
        try:
            from audio_service.application.queries import AssessAudioQualityQuery
            result = self.query_handler.handle_assess_audio_quality(
                AssessAudioQualityQuery(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def ProcessAudio(self, request, context=None):
        """音频处理（降噪/增益调整/剪辑，INT-820 §3.3.2 处理）"""
        try:
            data = _loads(request.data, {})
            from audio_service.application.commands import ProcessAudioCommand
            result = self.cmd_handler.handle_process_audio(
                ProcessAudioCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")


# ==================== 服务器数据面 AudioConfigService ====================

class DataPlaneAudioConfigServicer(AudioConfigServiceServicer):
    """服务器（AUDIO_ROLE=server）注册的 AudioConfigService。

    数据面容器没有声卡（见 docs/audio服务拆分方案.md §3.1/§5.1），试听两 RPC
    只在执行机 audio_agent 提供：在此显式返回 UNIMPLEMENTED，避免调用方把
    试听误路由到数据面（旧的 AudioConfigServiceServicer 会让它“看起来实现”）。
    """

    _PREVIEW_ONLY_MSG = '{} 仅在执行机 audio_agent 提供（AUDIO_ROLE=agent）'

    def _abort_preview(self, context, name):
        message = self._PREVIEW_ONLY_MSG.format(name)
        if context is None:
            # 直接实例化调用的单测/脚本没有 gRPC context，用异常表达同一语义
            raise NotImplementedError(message)
        context.abort(grpc.StatusCode.UNIMPLEMENTED, message)

    def PreviewAudio(self, request, context=None):
        self._abort_preview(context, 'PreviewAudio')

    def StopPreviewAudio(self, request, context=None):
        self._abort_preview(context, 'StopPreviewAudio')


# ==================== 执行机试听专用 AudioConfigService ====================

class PreviewAudioConfigServicer(e2e_grpc.AudioConfigServiceServicer):
    """执行机（AUDIO_ROLE=agent）注册的 AudioConfigService 裁剪版。

    agent 只持有声卡、不持有 DB：仅实现试听两 RPC，其余方法未定义，
    gRPC 生成注册器会自动把未实现方法挂成 UNIMPLEMENTED。
    """

    def __init__(self):
        self._cmd_handler = None

    @property
    def cmd_handler(self):
        if self._cmd_handler is None:
            from audio_service.application.handlers import audio_command_handler
            self._cmd_handler = audio_command_handler
        return self._cmd_handler

    def _wrap(self, result):
        return e2e_pb.AudioConfigResponse(
            success=result.get('success', False),
            message=result.get('message', ''),
            data=_dumps(result.get('data')),
        )

    def PreviewAudio(self, request, context=None):
        try:
            from shared.infrastructure.user_context import set_current_user_id, user_id_from_context
            set_current_user_id(user_id_from_context(context))
            data = _loads(request.data, {})
            from audio_service.application.commands import PreviewAudioCommand
            result = self.cmd_handler.handle_preview_audio(
                PreviewAudioCommand(audio_id=request.audio_id, data=data)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")

    def StopPreviewAudio(self, request, context=None):
        try:
            from audio_service.application.commands import StopPreviewAudioCommand
            result = self.cmd_handler.handle_stop_preview_audio(
                StopPreviewAudioCommand(audio_id=request.audio_id)
            )
            return self._wrap(result)
        except Exception as e:
            return e2e_pb.AudioConfigResponse(success=False, message=str(e), data="")


__all__ = [
    "AudioServiceServicer",
    "PlaybackServiceServicer",
    "AudioConfigServiceServicer",
    "DataPlaneAudioConfigServicer",
    "PreviewAudioConfigServicer",
]
