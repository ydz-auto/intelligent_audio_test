# -*- coding: utf-8 -*-
"""报告公共辅助方法集合（report_service 版本）。

从 api_gateway/application/services/report/report_helpers.py 迁移而来，
保持 ReportHelpers 类原有逻辑不变，仅做以下调整：
- 移除直接数据库访问（PO / get_db_session），改为通过 gRPC 客户端获取数据
- 移除 api_gateway 专属依赖（response / error_codes / sqlalchemy / storage / pandas 等）
- gRPC helper 函数统一从 report_service.infrastructure.clients.grpc_clients 导入
- ReportUtils / ReportQueryBuilder 导入路径切换到 report_service

本模块不包含导出（Excel/ZIP）相关逻辑，该部分仍由 api_gateway 负责。
"""

import json
import logging
import threading

from shared.models.common_enums import FieldType, TaskStatus
from shared.utils.log_handler import log_not_emit
from shared.utils.number_utils import to_finite_float
from report_service.application.services.report_utils import ReportUtils
from report_service.application.services.report_query_builder import ReportQueryBuilder
from report_service.domain.services.aggregation_strategies import (
    dimension_value_range,
    is_valid_dimension_value,
)

# 复用 grpc_clients 中已定义的 gRPC helper，避免重复实现
from report_service.infrastructure.clients.grpc_clients import (
    _grpc_algo_normalize_algorithm_params,
    _grpc_get_audio,
    _grpc_get_audios_by_ids,
    _grpc_get_playback_device,
    _grpc_get_playback_devices_by_ids,
    _grpc_get_devices_by_ids,
    _grpc_get_dimension_results_by_result_ids as _grpc_get_dim_results,
    _dim_id,
    _dim_name,
)

logger = logging.getLogger(__name__)

# 批量查询单次请求的 id 上限（避免大任务一次带上千 id）
_BATCH_LOOKUP_CHUNK = 200


def _id_key(value):
    """id 归一：批量查询返回的键可能是 int/str，统一按 int 对齐。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


class ReportLookupCache:
    """单次报告生成内共享的只读 gRPC 查询缓存（线程安全）。

    逐用例组装会对同一批音频、播放设备、算法参数反复调用
    audio_service / device_service / algorithm_service（真实大任务实测
    GetAudio、NormalizeAlgorithmParams 各 1300+ 次、播放设备批量查询 600+ 次）。
    这些值在一次生成内稳定且只读，先按用例配置批量预取，未命中的再补取，
    把 RPC 次数降到「唯一 id 数」量级。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._audios = {}
        self._playback_devices = {}
        self._devices = {}
        self._normalized = {}

    # ── 通用批量预取 ──────────────────────────────────────────────
    def _prefetch(self, store, ids, fetch):
        """批量拉取缺失 id 并写入 store；fetch 成功时把未返回的 id 记为 None。"""
        keys = []
        for value in ids:
            if value in (None, ''):
                continue
            key = _id_key(value)
            if key not in keys:
                keys.append(key)
        missing = []
        with self._lock:
            for key in keys:
                if key not in store:
                    missing.append(key)
        for start in range(0, len(missing), _BATCH_LOOKUP_CHUNK):
            chunk = missing[start:start + _BATCH_LOOKUP_CHUNK]
            try:
                fetched = fetch(chunk) or {}
            except Exception:
                logger.debug('报告批量查询失败 ids=%s', chunk, exc_info=True)
                continue
            with self._lock:
                for key, value in fetched.items():
                    store[_id_key(key)] = value
                # 整片空返回可能是对端静默失败，不标记为「确实不存在」，
                # 留给逐条回退确认，避免一次失败丢掉整批音频/设备。
                if fetched:
                    for key in chunk:
                        store.setdefault(key, None)
        return True

    # ── 音频 ──────────────────────────────────────────────────────
    def prefetch_audios(self, audio_ids):
        self._prefetch(self._audios, audio_ids, _grpc_get_audios_by_ids)

    def get_audio(self, audio_id):
        key = _id_key(audio_id)
        with self._lock:
            if key in self._audios:
                return self._audios[key]
        self._prefetch(self._audios, [key], _grpc_get_audios_by_ids)
        with self._lock:
            if key in self._audios:
                return self._audios[key]
        # 批量查询降级（异常）时回退单条查询
        audio = _grpc_get_audio(key)
        with self._lock:
            self._audios[key] = audio
        return audio

    # ── 设备 / 播放设备 ───────────────────────────────────────────
    def prefetch_playback_devices(self, device_ids):
        self._prefetch(self._playback_devices, device_ids,
                       _grpc_get_playback_devices_by_ids)

    def prefetch_devices(self, device_ids):
        self._prefetch(self._devices, device_ids, _grpc_get_devices_by_ids)

    def _device_names(self, store, device_ids, fetch):
        ids = list(device_ids)
        self._prefetch(store, ids, fetch)
        with self._lock:
            names = {}
            for did in ids:
                key = _id_key(did)
                names[key] = (store.get(key) or {}).get('name')
            return names

    def get_playback_device_names(self, device_ids):
        return self._device_names(
            self._playback_devices, device_ids, _grpc_get_playback_devices_by_ids)

    def get_device_names(self, device_ids):
        return self._device_names(self._devices, device_ids, _grpc_get_devices_by_ids)

    # ── 算法参数规范化 ────────────────────────────────────────────
    def normalize_algorithm_params(self, algorithm_params):
        try:
            key = json.dumps(algorithm_params, sort_keys=True,
                             ensure_ascii=False, default=str)
        except Exception:
            return _grpc_algo_normalize_algorithm_params(algorithm_params)
        with self._lock:
            if key in self._normalized:
                return self._normalized[key]
        value = _grpc_algo_normalize_algorithm_params(algorithm_params)
        with self._lock:
            self._normalized[key] = value
        return value

    # ── 构造 ──────────────────────────────────────────────────────
    @classmethod
    def from_test_cases(cls, test_cases, mode='task'):
        """按用例配置收集音频/播放设备 id 并批量预取。"""
        cache = cls()
        dev_id_key = 'device_id' if mode == 'compare' else 'playback_device_id'
        audio_ids = []
        device_ids = []
        for test_case in test_cases or []:
            config = (test_case.get('config') if isinstance(test_case, dict)
                      else getattr(test_case, 'config', None)) or {}
            for round_item in config.get('rounds') or []:
                if not isinstance(round_item, dict):
                    continue
                for audio_cfg in round_item.get('audios') or []:
                    if not isinstance(audio_cfg, dict):
                        continue
                    if audio_cfg.get('audio_id'):
                        audio_ids.append(audio_cfg['audio_id'])
                    dev_id = audio_cfg.get(dev_id_key)
                    if dev_id not in (None, ''):
                        device_ids.append(dev_id)
                if mode != 'compare':
                    bg_noise = round_item.get('backgroundNoise') or {}
                    if bg_noise.get('audio_id'):
                        audio_ids.append(bg_noise['audio_id'])
                    noise_dev = bg_noise.get(dev_id_key)
                    if noise_dev not in (None, ''):
                        device_ids.append(noise_dev)
        cache.prefetch_audios(audio_ids)
        if mode == 'compare':
            cache.prefetch_devices(device_ids)
        else:
            cache.prefetch_playback_devices(device_ids)
        return cache

# 报告音频项的播放地址：指向网关已挂载的音频流端点
# （GET /api/v1/audios/{id}/stream 返 JSON 预签名 URL，前端以该 URL 播放）。
# INT-1556：此前 task 模式输出 /api/audios/play/{id}，网关并无该路由（404），
# 且与 compare 模式的口径不一致；两种模式统一到同一可用的流端点。
AUDIO_STREAM_URL_TEMPLATE = '/api/v1/audios/{id}/stream'


class ReportHelpers:
    """报告公共辅助方法集合。

    承载从 ReportQueryService 拆分出的公共辅助方法，
    保持原有逻辑不变，仅做文件拆分。
    """

    # ------------------------------------------------------------------
    # 公共辅助方法（原 ReportControllerBase）
    # ------------------------------------------------------------------

    # 公共函数：根据参数键名推断 param_type
    #
    # 推断规则配置：按顺序匹配关键词 → FieldType。
    # 与前端 domain/constants/paramTypeRules.ts 的 PARAM_TYPE_KEYWORD_RULES 保持一致。
    # 注：'timestamp' 含 'time'，仅需匹配 'time'。
    _PARAM_TYPE_KEYWORD_RULES = (
        ('rttm', FieldType.RTTM),
        ('stm', FieldType.STM),
        ('audio', FieldType.AUDIO),
        ('time', FieldType.TIMESTAMP),
    )

    @classmethod
    def _infer_param_type(cls, param_key: str) -> str:
        key_lower = param_key.lower()
        for keyword, field_type in cls._PARAM_TYPE_KEYWORD_RULES:
            if keyword in key_lower:
                return field_type.value
        return FieldType.TEXT.value

    # 公共函数：构建报告音频列表（统一 task 和 compare 两种模式）
    @staticmethod
    def _build_audios_list(test_case, mode='task', lookup_cache=None):
        """
        构建 audios_list，支持两种字段命名模式：
        - mode='task':  使用 playback_device_id / playbackDeviceName
        - mode='compare': 使用 device_id / device_name / audio_type

        lookup_cache: ReportLookupCache，传入时音频/设备/算法参数走生成级缓存，
        避免逐用例重复打 gRPC（逐条回退保持原行为）。
        """
        from shared.utils.testcase_helpers import get_algorithm_params_dict_for_columns

        config = (test_case.get('config') if isinstance(test_case, dict) else test_case.config) or {}
        rounds = config.get('rounds', [])
        if not rounds:
            return []

        # 算法参数：新数据在 algorithm_params 独立列（按轮分组），
        # 旧数据回退 rounds[0].algorithmParams。交叠参数必须与播放侧同口径。
        algorithm_params_col = (test_case.get('algorithm_params') if isinstance(test_case, dict)
                                else getattr(test_case, 'algorithm_params', None))
        legacy_algo_params = {}
        if isinstance(rounds[0], dict):
            legacy_algo_params = rounds[0].get('algorithmParams') or {}

        audios_list = []
        is_compare = (mode == 'compare')

        # 字段名映射
        if is_compare:
            dev_id_key = 'device_id'
            dev_name_key = 'device_name'
            noise_spl_key = 'noise_spl'
            play_order_key = 'play_order'
        else:
            dev_id_key = 'playback_device_id'
            dev_name_key = 'playbackDeviceName'
            noise_spl_key = 'spl'
            play_order_key = 'play_order'

        # 收集所有轮的设备 ID
        all_device_ids = set()
        for round_item in rounds:
            if not isinstance(round_item, dict):
                continue
            for audio_cfg in round_item.get('audios', []):
                dev_id = audio_cfg.get(dev_id_key)
                if dev_id and dev_id != '':
                    all_device_ids.add(dev_id)
            if not is_compare:
                bg_noise = round_item.get('backgroundNoise') or {}
                noise_dev = bg_noise.get(dev_id_key)
                if noise_dev and noise_dev != '':
                    all_device_ids.add(noise_dev)

        # 通过 gRPC 批量查询设备（Device 或 PlaybackDevice）
        devices = {}
        if all_device_ids:
            if lookup_cache is not None:
                devices = (lookup_cache.get_device_names(list(all_device_ids))
                           if is_compare
                           else lookup_cache.get_playback_device_names(list(all_device_ids)))
            elif is_compare:
                dev_map = _grpc_get_devices_by_ids(list(all_device_ids))
                devices = {k: v.get('name') for k, v in dev_map.items()}
            else:
                dev_map = _grpc_get_playback_devices_by_ids(list(all_device_ids))
                devices = {k: v.get('name') for k, v in dev_map.items()}

        # speaker 感知时间轴：{audio_id: set(speakers)}（与播放侧同口径）
        speakers_map = {}
        per_round_dry = []
        noise_audios = []
        for round_item in rounds:
            if not isinstance(round_item, dict):
                continue
            round_number = round_item.get('roundNumber') or round_item.get('round_number') or 1
            round_dry = []

            for audio_cfg in round_item.get('audios', []):
                audio_id = audio_cfg.get('audio_id')
                if audio_id:
                    audio = (lookup_cache.get_audio(audio_id)
                             if lookup_cache is not None
                             else _grpc_get_audio(audio_id))
                    if audio:
                        speakers_map[audio.get('id')] = ReportHelpers._collect_audio_speakers(audio)
                        dev_id = audio_cfg.get(dev_id_key)
                        if dev_id == '':
                            dev_id = None
                        audio_item = {
                            "id": audio.get('id'),
                            "filename": audio.get('original_filename') or audio.get('name'),
                            "duration": audio.get('duration'),
                            "url": AUDIO_STREAM_URL_TEMPLATE.format(id=audio.get('id')),
                            "spl": audio_cfg.get('spl'),
                            "play_order" if is_compare else "playOrder": audio_cfg.get('play_order'),
                            dev_id_key if is_compare else "playbackDeviceId": dev_id,
                            dev_name_key if is_compare else "playbackDeviceName": devices.get(int(dev_id)) if dev_id else None,
                            "label": audio_cfg.get('label') if not is_compare else None,
                            "roundNumber": round_number,
                        }
                        # 移除 None 值的 label 键（compare 模式不加 label）
                        if is_compare:
                            audio_item.pop('label', None)
                        audios_list.append(audio_item)
                        round_dry.append(audio_item)

            # 噪声
            background_noise = round_item.get('backgroundNoise') or {}
            if background_noise.get('audio_id'):
                noise_audio = (lookup_cache.get_audio(background_noise['audio_id'])
                               if lookup_cache is not None
                               else _grpc_get_audio(background_noise['audio_id']))
                if noise_audio:
                    noise_item = {
                        "id": noise_audio.get('id'),
                        "filename": noise_audio.get('name'),
                        "duration": noise_audio.get('duration'),
                        "url": AUDIO_STREAM_URL_TEMPLATE.format(id=noise_audio.get('id')),
                        noise_spl_key: background_noise.get('spl'),
                        "roundNumber": round_number,
                    }
                    if not is_compare:
                        noise_item["playOrder"] = None
                        noise_item["playbackDeviceId"] = None
                        noise_item["playbackDeviceName"] = None
                        noise_item["label"] = None
                    noise_audios.append(noise_item)

            # INT-134：compare 模式不再 extend(round_dry)——音频项已在上方
            # 无条件 append 过一次，再 extend 会同一音频重复入列
            per_round_dry.append((round_number, round_dry))

        # 每轮内部排序：playOrder=0 必须排最前（旧实现 `or 999` 把 0 当成假值）。
        sort_key = play_order_key if is_compare else 'playOrder'

        def _play_order_sort_key(item):
            value = item.get(sort_key)
            if value is None:
                return (1, 0.0)
            try:
                return (0, float(value))
            except (TypeError, ValueError):
                return (1, 0.0)

        for _, round_dry in per_round_dry:
            round_dry.sort(key=_play_order_sort_key)

        # 按轮次计算 timeline：交叠参数按轮取（优先独立列，旧数据回退首轮 algorithmParams）
        global_offset = 0
        for round_number, round_dry in per_round_dry:
            round_algo_params = get_algorithm_params_dict_for_columns(
                algorithm_params_col, round_number)
            if not round_algo_params:
                round_algo_params = legacy_algo_params
            _overlap_params = (
                (lookup_cache.normalize_algorithm_params(round_algo_params)
                 if lookup_cache is not None
                 else _grpc_algo_normalize_algorithm_params(round_algo_params))
                if round_algo_params else {}
            )
            try:
                overlap_time = max(0.0, float(_overlap_params.get('overlap_time', 0) or 0))
            except (ValueError, TypeError):
                overlap_time = 0.0
            try:
                overlap_rate = max(0.0, min(1.0, float(_overlap_params.get('overlap_rate', 0) or 0)))
            except (ValueError, TypeError):
                overlap_rate = 0.0

            prev_end_time = 0
            for i, audio_item in enumerate(round_dry):
                duration = audio_item.get('duration') or 0
                if i == 0:
                    timeline_start = global_offset
                else:
                    prev_speakers = speakers_map.get(round_dry[i - 1].get('id')) or set()
                    curr_speakers = speakers_map.get(audio_item.get('id')) or set()
                    if curr_speakers & prev_speakers:
                        # 相邻音频有共同 speaker → 顺序播放（与播放侧规则一致）
                        timeline_start = prev_end_time
                    elif overlap_time > 0:
                        timeline_start = prev_end_time - overlap_time
                        if timeline_start < global_offset:
                            timeline_start = global_offset
                    elif overlap_rate > 0:
                        elapsed = prev_end_time - global_offset
                        timeline_start = global_offset + elapsed * (1 - overlap_rate)
                    else:
                        timeline_start = prev_end_time
                audio_item['timelineStart'] = round(timeline_start, 3)
                audio_item['timelineEnd'] = round(timeline_start + duration, 3)
                prev_end_time = timeline_start + duration
            global_offset = prev_end_time

        for noise_item in noise_audios:
            noise_item['timelineStart'] = 0
            noise_item['timelineEnd'] = round(noise_item.get('duration') or 0, 3)

        audios_list.extend(noise_audios)
        return audios_list

    @staticmethod
    def _collect_audio_speakers(audio):
        """从音频 gRPC 详情的 annotations 提取 speaker 集合。

        与播放侧 shared.audio_mix.timeline
        .speakers_from_annotation_data 同口径：只看 segments[].speaker。
        """
        speakers = set()
        for ann in (audio or {}).get('annotations') or []:
            if not isinstance(ann, dict):
                continue
            data = ann.get('data')
            if isinstance(data, dict):
                segments = data.get('segments') or []
            elif isinstance(data, list):
                segments = data
            else:
                segments = []
            for seg in segments:
                if isinstance(seg, dict) and seg.get('speaker'):
                    speakers.add(seg['speaker'])
        return speakers

    # 公共函数：解析API请求体JSON
    @staticmethod
    def parse_api_request(api_request):
        if isinstance(api_request, str):
            import json
            try:
                api_request = json.loads(api_request)
            except json.JSONDecodeError:
                logger.debug("解析 API 请求体 JSON 失败，已保留原始字符串", exc_info=True)
        return api_request

    # 公共函数：获取任务执行标识前缀
    @staticmethod
    def get_task_time_prefix(task):
        return ReportUtils.get_task_time_prefix(task)

    # 公共函数：获取设备或API名称作为资源，使用ID+名称确保唯一性
    @staticmethod
    def get_resource_name(result, task=None, use_time_prefix=False):
        return ReportUtils.get_resource_name(result, task, use_time_prefix)

    # 公共函数：多设备参考分组键（设备稳定标识，不使用展示名）
    @staticmethod
    def get_device_resource_key(result):
        return ReportUtils.get_device_resource_key(result)

    # 公共函数：提取维度得分
    @staticmethod
    def extract_dimension_values(result_id, all_dimensions, dim_results_map=None, fill_missing=True,
                                 aggregated_values=None):
        """提取测试结果的维度得分（多轮场景取值优先级）：

        1. 有 overall（round_number=None）记录且值非空 → 取 overall 的值
        2. 缺失时取 algorithm_result.aggregated 的 ``avg_{dim}``（RoundAggregator 聚合）
        3. 仍缺失 → 取各轮（round_number != None）记录的算术平均
        4. 只有一轮 → 取该轮的值

        Args:
            aggregated_values: 可选，``ReportUtils.extract_aggregated_overall(result)``
                的结果；调用方持有完整 result 对象时传入，保证与报告用例级指标同口径。
        """
        dim_values = {}
        aggregated_values = aggregated_values or {}

        if all_dimensions is None:
            log_not_emit('ERROR', 'report_controller_base', f'all_dimensions is None in extract_dimension_values for result {result_id}', category='report')
            return dim_values

        # dim_id -> name 映射
        dim_id_to_name = {_dim_id(d): _dim_name(d) for d in all_dimensions}
        dim_ranges = {_dim_id(d): dimension_value_range(d) for d in all_dimensions}

        # 获取维度结果行：优先使用预先查询好的映射表，避免循环内查询数据库
        if dim_results_map is not None:
            result_dims = dim_results_map.get(result_id, [])
        else:
            # gRPC 兜底：通过 evaluation_service 查询单个 result 的维度结果
            result_dims = _grpc_get_dim_results([result_id]).get(result_id, [])

        # 收集各维度的 overall 值和各轮值
        dim_overall = {}   # dim_id -> value
        dim_rounds = {}    # dim_id -> [value, ...]
        dim_overall_invalid = set()  # 整体值超出有效范围的维度：按用例口径整条剔除
        for dr in result_dims:
            if isinstance(dr, dict):
                dim_id = dr.get('dimension_id')
                dim_val = dr.get('dimension_value')
                dim_round = dr.get('round_number')
            else:
                dim_id = getattr(dr, 'dimension_id', None)
                dim_val = getattr(dr, 'dimension_value', None)
                dim_round = getattr(dr, 'round_number', None)

            if dim_id and dim_id in dim_id_to_name:
                # 只丢 None/NaN/Inf 与超出维度有效值范围的值，保留合法 0（WER=0、混淆率=0 等）
                finite_value = to_finite_float(dim_val)
                if finite_value is None:
                    continue
                valid = is_valid_dimension_value(
                    finite_value, value_range=dim_ranges.get(dim_id))
                if dim_round is None:
                    if not valid:
                        dim_overall_invalid.add(dim_id)
                        continue
                    dim_overall[dim_id] = finite_value
                elif valid:
                    dim_rounds.setdefault(dim_id, []).append(finite_value)

        for dim_id, dim_name in dim_id_to_name.items():
            value_range = dim_ranges.get(dim_id)
            # 整体值超出有效范围：按用例口径从分子分母中剔除，不用轮次值替代
            if dim_id in dim_overall_invalid:
                if fill_missing:
                    dim_values[dim_name] = None
                continue
            aggregated_value = to_finite_float(aggregated_values.get(dim_name))
            if aggregated_value is not None and not is_valid_dimension_value(
                    aggregated_value, value_range=value_range):
                aggregated_value = None
            if dim_overall.get(dim_id) is not None:
                dim_values[dim_name] = dim_overall[dim_id]
            elif aggregated_value is not None:
                dim_values[dim_name] = aggregated_value
            elif dim_rounds.get(dim_id):
                scores = dim_rounds[dim_id]
                dim_values[dim_name] = round(sum(scores) / len(scores), 4)
            elif fill_missing:
                dim_values[dim_name] = None
        return dim_values

    # 公共函数：构建结果信息
    @staticmethod
    def resolve_result_type(result, resource=None):
        """解析结果行的 result_type（realtime / final / recording / default）。

        优先级：结果行字段 → DB 轻量载荷 → 资源键后缀。历史报告的结果行常缺该
        字段，导致同设备多结果类型在前端无法区分；统一在此回填。
        """
        from report_service.application.services.report_utils.resource_mixin import (
            result_type_from_db_payload,
            result_type_from_resource_key,
        )

        def _pick(obj, key):
            return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

        declared = _pick(result, 'result_type')
        if declared and str(declared).strip() and str(declared).strip().lower() != 'default':
            return str(declared).strip().lower()

        payload = _pick(result, 'result_data')
        if payload is not None:
            value = result_type_from_db_payload(payload)
            if value and str(value).strip() and str(value).strip().lower() != 'default':
                return str(value).strip().lower()

        if resource:
            value = result_type_from_resource_key(resource)
            if value:
                return value
        return 'default'

    @staticmethod
    def build_result_info(result):
        if isinstance(result, dict):
            execution_status = result.get('execution_status')
            created_at = result.get('created_at')
        else:
            execution_status = getattr(result, 'execution_status', None)
            created_at = getattr(result, 'created_at', None)

        def _to_iso(value):
            if value is None:
                return None
            if hasattr(value, 'isoformat'):
                return value.isoformat()
            return value if isinstance(value, str) else None

        return {
            "status": "成功" if execution_status == TaskStatus.COMPLETED.value else "失败",
            "start_time": _to_iso(created_at),
            "end_time": _to_iso(created_at)
        }

    # 公共函数：计算正态分布数据
    @staticmethod
    def calculate_normal_distribution(raw_data):
        """
        计算正态分布数据，包括统计信息、区间百分比和分布曲线

        参数：
        raw_data: dict - 原始数据，格式为 {resource: {dim_name: [values]}}

        返回：
        dict - 正态分布数据，格式为 {resource: {dim_name: {statistics, interval_percentages, distribution}}}
        """
        import numpy as np
        normal_distribution_data = {}

        for resource in raw_data:
            normal_distribution_data[resource] = {}
            for dim_name in raw_data[resource]:
                values = raw_data[resource][dim_name]
                count = len(values)

                if count > 0:
                    # 处理原始数据中的NaN值
                    values = np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)

                    # 计算基本统计信息
                    mean = np.mean(values)
                    std = np.std(values)
                    min_val = np.min(values)
                    max_val = np.max(values)
                    median = np.median(values)

                    # 计算四分位数
                    if count >= 4:
                        q1 = np.percentile(values, 25)
                        q3 = np.percentile(values, 75)
                    elif count >= 2:
                        q1 = values[0]
                        q3 = values[-1]
                    else:
                        q1 = values[0]
                        q3 = values[0]

                    # 尾部分位数 P90/P95（样本不足时退化为极值，与四分位同口径）
                    ordered = np.sort(values)
                    if count >= 4:
                        p90 = np.percentile(ordered, 90)
                        p95 = np.percentile(ordered, 95)
                    elif count >= 2:
                        p90 = ordered[-1]
                        p95 = ordered[-1]
                    else:
                        p90 = ordered[0]
                        p95 = ordered[0]

                    # 计算区间百分比
                    if count > 1 and std > 0:
                        # 正方向区间百分比
                        within_plus_1std = len([v for v in values if v <= mean + std]) / count * 100
                        within_plus_2std = len([v for v in values if v <= mean + 2 * std]) / count * 100
                        within_plus_3std = len([v for v in values if v <= mean + 3 * std]) / count * 100
                        beyond_plus_3std = len([v for v in values if v > mean + 3 * std]) / count * 100

                        # 负方向区间百分比
                        within_minus_1std = len([v for v in values if v >= mean - std]) / count * 100
                        within_minus_2std = len([v for v in values if v >= mean - 2 * std]) / count * 100
                        within_minus_3std = len([v for v in values if v >= mean - 3 * std]) / count * 100
                        beyond_minus_3std = len([v for v in values if v < mean - 3 * std]) / count * 100
                    else:
                        # 只有一个数据点或标准差为0时，所有区间百分比为0
                        within_plus_1std = 0.0
                        within_plus_2std = 0.0
                        within_plus_3std = 0.0
                        beyond_plus_3std = 0.0
                        within_minus_1std = 0.0
                        within_minus_2std = 0.0
                        within_minus_3std = 0.0
                        beyond_minus_3std = 0.0

                    # 处理统计信息中的NaN值
                    mean = float(round(float(np.nan_to_num(mean, nan=0.0)), 2))
                    std = float(round(float(np.nan_to_num(std, nan=0.0)), 2))
                    min_val = float(round(float(np.nan_to_num(min_val, nan=0.0)), 2))
                    q1 = float(round(float(np.nan_to_num(q1, nan=0.0)), 2))
                    median = float(round(float(np.nan_to_num(median, nan=0.0)), 2))
                    q3 = float(round(float(np.nan_to_num(q3, nan=0.0)), 2))
                    p90 = float(round(float(np.nan_to_num(p90, nan=0.0)), 2))
                    p95 = float(round(float(np.nan_to_num(p95, nan=0.0)), 2))
                    max_val = float(round(float(np.nan_to_num(max_val, nan=0.0)), 2))

                    normal_distribution_data[resource][dim_name] = {
                        "raw_values": values.tolist(),
                        "statistics": {
                            "count": count,
                            "mean": mean,
                            "std": std,
                            "min": min_val,
                            "q1": q1,
                            "median": median,
                            "q3": q3,
                            "p90": p90,
                            "p95": p95,
                            "max": max_val
                        },
                        "interval_percentages": {
                            "positive": {
                                "within_plus_1std": float(round(np.nan_to_num(within_plus_1std, nan=0.0), 1)),
                                "within_plus_2std": float(round(np.nan_to_num(within_plus_2std, nan=0.0), 1)),
                                "within_plus_3std": float(round(np.nan_to_num(within_plus_3std, nan=0.0), 1)),
                                "beyond_plus_3std": float(round(np.nan_to_num(beyond_plus_3std, nan=0.0), 1))
                            },
                            "negative": {
                                "within_minus_1std": float(round(np.nan_to_num(within_minus_1std, nan=0.0), 1)),
                                "within_minus_2std": float(round(np.nan_to_num(within_minus_2std, nan=0.0), 1)),
                                "within_minus_3std": float(round(np.nan_to_num(within_minus_3std, nan=0.0), 1)),
                                "beyond_minus_3std": float(round(np.nan_to_num(beyond_minus_3std, nan=0.0), 1))
                            }
                        }
                    }
                else:
                    # 没有数据点
                    normal_distribution_data[resource][dim_name] = {
                        "raw_values": [],
                        "statistics": {
                            "count": 0,
                            "mean": 0,
                            "std": 0,
                            "min": 0,
                            "q1": 0,
                            "median": 0,
                            "q3": 0,
                            "p90": 0,
                            "p95": 0,
                            "max": 0
                        },
                        "interval_percentages": {
                            "positive": {
                                "within_plus_1std": 0.0,
                                "within_plus_2std": 0.0,
                                "within_plus_3std": 0.0,
                                "beyond_plus_3std": 0.0
                            },
                            "negative": {
                                "within_minus_1std": 0.0,
                                "within_minus_2std": 0.0,
                                "within_minus_3std": 0.0,
                                "beyond_minus_3std": 0.0
                            }
                        }
                    }

        return normal_distribution_data
