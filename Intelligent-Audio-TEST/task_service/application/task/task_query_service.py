# -*- coding: utf-8 -*-
"""TaskQueryService — 任务查询应用服务（读侧）。

从 TaskCrudService 拆分而来，专门处理任务读操作：
- list_tasks: 任务列表
- get_task_detail: 任务详情（含时间预估）
- get_task_progress: 任务实时进度
- get_task_stats: 任务统计
- get_case_detail: 用例执行详情（含算法结果/音频构建）
- get_case_results: 用例执行结果

约定：
- 所有方法返回 dict: {success, message, data, code?}
- 通过 task_read_model / task_repository 访问 DB，不直接持有 session
"""
from __future__ import annotations

import collections
import logging

from shared.infrastructure.storage import storage
from shared.utils.status_constants import ExecutionStatus, TaskStatus
from shared.utils.audio_path_utils import normalize_audio_path
from shared.domain.algorithm_result_builder import (
    build_algorithm_results_for_result,
    collect_dimension_aux_entries,
    apply_audio_file_fallback,
)
from shared.models.database import get_db_session

from task_service.core.time_utils import to_local_naive, to_utc_naive, utcnow
from task_service.infrastructure.read_models.task_read_model import task_read_model

logger = logging.getLogger(__name__)

# 展示用时间串统一格式（后端按东八区墙钟输出纯展示串，前端原样切片）
_DISPLAY_DATETIME_FORMAT = '%Y-%m-%d %H:%M:%S'

# 执行域「仍在跑」的状态：只有这两个状态才需要 ETA（预计完成时间）。
# 评估域状态（evaluating/reevaluating…）不在其中——重新评估不改执行时长，
# 也不该把已定格的执行时长换成预估值。
_LIVE_EXECUTION_STATUSES = (ExecutionStatus.RUNNING, TaskStatus.QUEUED)


class _TimeEstimateTask:
    """时间预估入参伪对象：calculate_time_estimate 只依赖这些字段。

    详情（read model dict）与列表行字段同构，统一由它构造，避免额外查一次 Task ORM。
    """

    __slots__ = (
        'id', 'status', 'total_cases', 'completed_cases', 'failed_cases',
        'started_at', 'completed_at', 'updated_at', 'actual_duration',
    )

    def __init__(self, row, started_at):
        self.id = row.get('id')
        self.status = row.get('status')
        self.total_cases = row.get('total_cases')
        self.completed_cases = row.get('completed_cases')
        self.failed_cases = row.get('failed_cases')
        self.started_at = started_at
        self.completed_at = None
        self.updated_at = None
        self.actual_duration = None


def _collect_case_audio_references(config: dict):
    """收集用例 config 被引用的音频 id，返回 (direct_ids, noise_ids) 两个 set。

    口径单点实现在 `shared/utils/testcase_helpers.collect_case_audio_references`
    （INT-2214 下沉；导出 / 导入校验 / 任务数据导出共用）：
    - direct：rounds[].audios[].audio_id / 顶层 audios[].audio_id /
      rounds[].audios[].interferers[].audio_id（干扰人）
    - noise：顶层 / 轮次级 / segment 级 background_noise|backgroundNoise

    用例侧与任务-用例关联侧复用，保证两种引用入口口径一致（INT-1306）。
    """
    from shared.utils import testcase_helpers as _case_helpers

    direct_ids, noise_ids = _case_helpers.collect_case_audio_references(config or {})
    return set(direct_ids), set(noise_ids)


def _collect_config_audio_ids(obj) -> set:
    """递归收集 config 中的 audio_id / audioId 取值（任务自定义配置结构）。

    INT-1306：任务 config 结构不固定（parallel/execution_mode/rounds 等），
    无法用固定 JSONB 路径，采用递归收集替代旧实现的全量字符串扫描。
    """
    ids = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('audio_id', 'audioId'):
                if isinstance(value, bool):
                    continue
                try:
                    ids.add(int(value))
                except (TypeError, ValueError):
                    pass
            ids |= _collect_config_audio_ids(value)
    elif isinstance(obj, list):
        for item in obj:
            ids |= _collect_config_audio_ids(item)
    return ids


def _collect_result_api_ids(results) -> list:
    """聚合本次任务结果行涉及的 API 实例 id（去重升序）。

    API 参数与输出声明已改为实例作用域（策略 + 覆盖），同一算法类型下可能
    同时存在多个 API，任务详情必须按实际出现的 api_id 逐个解析后取并集。
    """
    api_ids = set()
    for row in results or []:
        if not isinstance(row, dict):
            continue
        api_id = row.get('api_id')
        if api_id is None:
            api_id = (row.get('test_result') or {}).get('api_id')
        if api_id:
            try:
                api_ids.add(int(api_id))
            except (TypeError, ValueError):
                continue
    return sorted(api_ids)


def _merge_field_mappings(mappings) -> dict:
    """多个 api_id 的字段映射取并集（按 param_code 去重，先到先得）。"""
    merged = {}
    seen = {}
    for mapping in mappings:
        if not isinstance(mapping, dict):
            continue
        for section in ('result', 'reference'):
            bucket = merged.setdefault(section, [])
            keys = seen.setdefault(section, set())
            for row in mapping.get(section) or []:
                code = row.get('param_code') if isinstance(row, dict) else None
                if code is None or code in keys:
                    continue
                keys.add(code)
                bucket.append(row)
    return merged or {'result': [], 'reference': []}


def _merge_output_fields(field_lists) -> list:
    """多个 api_id 的输出字段取并集（按 source_param 去重，先到先得）。"""
    merged = []
    seen = set()
    for fields in field_lists:
        for row in fields or []:
            key = row.get('source_param') if isinstance(row, dict) else None
            if key is None or key in seen:
                continue
            seen.add(key)
            merged.append(row)
    return merged


class TaskQueryService:
    """任务查询应用服务（读侧）。"""

    def list_tasks(self, page=1, per_page=10, status=None,
                   device_type=None, algorithm_type=None,
                   search=None, start_date=None, end_date=None,
                   favorite=False, deleted=False, user_id=None,
                   evaluation_status=None, merged=False, cherry_pick=False,
                   execution_status=None, merge_type=None, stats=False,
                   visibility=None, tags=None, device_ids=None, case_ids=None) -> dict:
        """获取任务列表（device_type 按用例级被测设备类型过滤，可选）。

        favorite（INT-141）：仅当前用户收藏；deleted（INT-141）：仅回收站。
        evaluation_status（INT-301）：按任务级评估状态过滤（与执行状态并列）。
        merged（INT-298）：仅合并容器任务（对齐 V9.7.10 合并页签数据源）。
        cherry_pick（INT-339）：仅挑选合并容器任务（专有关系表存在性判定）。
        execution_status（INT-301 F1）：按任务级执行状态过滤（复用派生表达式，
            徽章展示与筛选命中同口径；与原始 status 过滤并存，兼容历史入口）。
        merge_type（INT-577）：合并方式快捷筛选（whole|picked）——网关已映射为
            merged/cherry_pick 布尔，此处透传（供兼容/审计）。
        stats（INT-577）：恒返回合并容器统计块（merged ∪ cherry_pick 并集）。
        visibility（INT-466）：可见性筛选（shared/private；None=全部）。
        """
        try:
            result = task_read_model.search_tasks(
                page=page, per_page=per_page, status=status,
                device_type=device_type,
                algorithm_type=algorithm_type,
                search=search, start_date=start_date, end_date=end_date,
                favorite=favorite, deleted=deleted, user_id=user_id,
                evaluation_status=evaluation_status, merged=merged,
                cherry_pick=cherry_pick, execution_status=execution_status,
                merge_type=merge_type, stats=stats,
                visibility=visibility,
                tags=tags, device_ids=device_ids, case_ids=case_ids,
            )
            self._attach_list_time_estimate(result.get('items') or [])
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"查询任务列表失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def check_audio_references(self, audio_ids) -> dict:
        """按 audio_id 集合查被测试用例/任务引用计数（INT-1306）。

        替代调用方逐页 ListTestCases / ListTasks 全量拉取：DB 侧单次扫描
        test_cases / test_tasks / task_case_relations 的 config，在内存聚合
        每个 audio_id 的引用计数后返回。无全量分页、无跨服务重复串行调用。

        data.references = {str(audio_id): {'testcase_audio': N,
                                            'testcase_noise': M,
                                            'task': K}}
        """
        from task_service.infrastructure.persistence.models import (
            Task as _Task,
            TaskCase as _TaskCase,
            TestCase as _TestCase,
        )
        try:
            audio_id_set = set()
            for aid in audio_ids:
                try:
                    audio_id_set.add(int(aid))
                except (TypeError, ValueError):
                    continue
            result = {
                str(aid): {'testcase_audio': 0, 'testcase_noise': 0, 'task': 0}
                for aid in audio_id_set
            }
            if not audio_id_set:
                return {'success': True, 'message': '', 'data': {'references': result}}

            session = get_db_session()
            try:
                # 1) 未删除测试用例 config：direct（rounds[].audios[].audio_id /
                #    顶层 audios[] / interferers[].audio_id）+ noise
                #    （background_noise / backgroundNoise，顶层 / 轮次级 / segment 级）
                case_audio_counts = collections.Counter()
                case_noise_counts = collections.Counter()
                case_configs = {}
                for tc_id, config in (
                    session.query(_TestCase.id, _TestCase.config)
                    .filter(_TestCase.deleted == False)  # noqa: E712
                    .all()
                ):
                    cfg = config or {}
                    case_configs[tc_id] = cfg
                    direct_ids, noise_ids = _collect_case_audio_references(cfg)
                    for aid in direct_ids:
                        case_audio_counts[aid] += 1
                    for aid in noise_ids:
                        case_noise_counts[aid] += 1

                # 2) 未删除任务引用：任务 config 内嵌 audio_id + 任务-用例关联（用例 config）
                task_audio_ids = {}
                for task_id, config in (
                    session.query(_Task.id, _Task.config)
                    .filter(_Task.deleted == False)  # noqa: E712
                    .all()
                ):
                    task_audio_ids[task_id] = _collect_config_audio_ids(config or {})
                for task_id, tc_id in session.query(_TaskCase.task_id, _TaskCase.test_case_id).all():
                    if task_id not in task_audio_ids:
                        continue  # 仅统计未删除任务
                    cfg = case_configs.get(tc_id)
                    if not cfg:
                        continue
                    # 与用例侧同口径（P1 覆盖修复）：direct + noise 全形态
                    direct_ids, noise_ids = _collect_case_audio_references(cfg)
                    task_audio_ids[task_id].update(direct_ids)
                    task_audio_ids[task_id].update(noise_ids)

                task_counts = collections.Counter()
                for task_id, ids in task_audio_ids.items():
                    for aid in ids:
                        if aid in audio_id_set:
                            task_counts[aid] += 1

                # 3) 聚合返回
                for aid in audio_id_set:
                    result[str(aid)]['testcase_audio'] = case_audio_counts.get(aid, 0)
                    result[str(aid)]['testcase_noise'] = case_noise_counts.get(aid, 0)
                    result[str(aid)]['task'] = task_counts.get(aid, 0)
                return {'success': True, 'message': '', 'data': {'references': result}}
            finally:
                session.close()
        except Exception as e:
            logger.error(f"检查音频引用失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_task_detail(self, task_id: int) -> dict:
        """获取单个任务详情。"""
        try:
            result = task_read_model.find_by_id_with_relations(task_id)
            if result is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}

            # 计算时间字段（详情/列表同一口径，见 _resolve_time_fields）
            try:
                expected_total_time_str, expected_complete_time_str, used_time_str = \
                    self._resolve_time_fields(result)
            except Exception as e:
                logger.warning(f"计算时间字段失败: {e}")

            result['expected_total_time'] = expected_total_time_str
            result['expected_complete_time'] = expected_complete_time_str
            result['used_time'] = used_time_str
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"获取任务详情失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_task_progress(self, task_id: int) -> dict:
        """获取任务实时进度。"""
        try:
            result = task_read_model.get_progress_detailed(task_id)
            if result is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"获取任务进度失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_task_labs(self, task_id: int) -> dict:
        """获取任务关联实验室（GET /api/tasks/{id}/labs，实验室扩展 INT-540）。"""
        try:
            result = task_read_model.get_task_labs(task_id)
            if result is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"获取任务实验室失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_task_stats(self, task_id: int) -> dict:
        """获取任务统计信息。"""
        try:
            result = task_read_model.get_task_stats(task_id)
            if result is None:
                return {'success': False, 'message': '未找到任务', 'data': None, 'code': 404}
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"获取任务统计失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_case_detail(self, task_id: int, case_id) -> dict:
        """获取单个用例的执行详情。"""
        try:
            raw = task_read_model.get_case_detail(task_id, str(case_id))
            if raw is None:
                return {'success': False, 'message': '未找到该任务关联的用例', 'data': None, 'code': 404}

            case_info = raw.get('case_info')
            results = raw.get('results', [])
            tc_dto = raw.get('tc', {})

            # 构建音频列表
            # TODO: 完整实现需要 ReadModel 返回足够字段以构建音频列表
            audios_list = []

            # 构建 algorithm_results 和 field_mapping
            # 7. 构建 algorithm_results：优先读取预提取快照，无快照时实时提取
            algorithm_type = case_info.get('algorithm_type', '') if case_info else ''
            algorithm_results = []
            field_mapping = {'result': [], 'reference': []}
            result_audios = {}

            try:
                from task_service.infrastructure.acl.algorithm_acl_repository import AlgorithmRepository
                _algo_repo = AlgorithmRepository()

                # API 声明按实例作用域解析：同一算法类型下可能涉及多个 api_id，
                # 逐个取值后取并集（无 api_id 时保留算法级口径，兼容物理任务）。
                api_scopes = _collect_result_api_ids(results) or [None]
                if algorithm_type:
                    field_mapping = _merge_field_mappings([
                        _algo_repo.algo_get_full_field_mapping(algorithm_type, api_id=api_id)
                        for api_id in api_scopes
                    ])

                # 7a. 收集所有维度 ID，批量查询 aux 参数（快照为空时才需要）
                output_fields = (
                    _merge_output_fields([
                        _algo_repo.algo_get_output_fields(algorithm_type, api_id=api_id)
                        for api_id in api_scopes
                    ]) if algorithm_type else []
                )
                # 设备输出声明只用于轮内子键类型/展示名解析，不进展示字段清单
                device_output_fields = (
                    _algo_repo.algo_get_device_output_fields(algorithm_type) if algorithm_type else []
                )

                # 构建 aux_params_map（与 report_service 逻辑一致）
                aux_params_map = {}
                all_dim_ids = set()
                dim_id_to_name = {}
                for pr in results:
                    for dim in pr.get('dimensions', []):
                        # dimension_id 优先（id 是 TRD 行主键，不能当维度 id 用）
                        dim_id = dim.get('dimension_id') or dim.get('id')
                        if dim_id:
                            all_dim_ids.add(dim_id)
                            if dim_id not in dim_id_to_name:
                                dim_id_to_name[dim_id] = dim.get('name') or dim.get('dimension_name') or ''
                if all_dim_ids:
                    try:
                        from shared.clients.grpc_clients import get_algorithm_config_service_stub
                        from shared.proto import task_service_pb2 as task_pb
                        from shared.utils.grpc_json import loads as _loads
                        stub = get_algorithm_config_service_stub()
                        for dim_id in all_dim_ids:
                            resp = stub.GetDimensionParams(task_pb.GetDimensionParamsRequest(dimension_id=dim_id))
                            if not resp.success:
                                continue
                            data = _loads(resp.data, None)
                            items = data.get('params', []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                            for p in items:
                                if not isinstance(p, dict):
                                    continue
                                if p.get('param_direction') != 'output':
                                    continue
                                if p.get('output_role') != 'aux':
                                    continue
                                if not p.get('visible_in_report'):
                                    continue
                                # GetDimensionParams 不下发 dimension_name，按维度 id 解析维度名
                                dim_name = dim_id_to_name.get(dim_id) or p.get('dimension_name') or ''
                                if dim_id not in aux_params_map:
                                    aux_params_map[dim_id] = []
                                aux_params_map[dim_id].append({'param': p, 'dimension_name': dim_name})
                    except Exception:
                        pass

                for i, result in enumerate(results):
                    pr = results[i]
                    resource = pr.get('device_name') or pr.get('api_name') or f'result_{result.get("id")}'

                    # 优先读取预提取的 algorithm_results（存在 result_data 里）
                    r_data = result.get('result_data') or {}
                    if not isinstance(r_data, dict):
                        r_data = {}

                    # 收集该 result 的维度行（含 api_raw_response，用于 aux 明细提取）
                    result_dim_rows = pr.get('dimensions') or []

                    snapshot = r_data.get('algorithm_results')
                    if snapshot:
                        start = len(algorithm_results)
                        algorithm_results.extend(snapshot)
                        # 快照预提取通常只含设备/API 原始输出（dimension_name 为空），
                        # 「评估结果」维度明细块按 TRD api_raw_response 补充提取
                        _merge_case_aux_entries(
                            algorithm_results, result_dim_rows, aux_params_map,
                            resource, r_data)
                        _stamp_result_identity(algorithm_results[start:], result)
                        continue

                    # 快照为空时回退到实时提取（兼容旧数据）
                    algo_res = result.get('algorithm_result') or {}
                    if not isinstance(algo_res, dict):
                        algo_res = {}

                    if not (algo_res or r_data):
                        continue

                    start = len(algorithm_results)
                    algorithm_results.extend(
                        build_algorithm_results_for_result(
                            result, resource, algo_res, r_data,
                            aux_params_map, result_dim_rows,
                            output_fields, algorithm_type,
                            normalize_audio_path_fn=_normalize_audio_path_for_task,
                            device_output_fields=device_output_fields,
                        )
                    )
                    _stamp_result_identity(algorithm_results[start:], result)
            except Exception as e:
                logger.warning(f"构建 algorithm_results 失败: {e}")

            # ai_wav 空值回退 wav_path（无录屏驱动把 AI 音频塞进 wav_path）
            apply_audio_file_fallback(algorithm_results)

            # 构建 devices 列表和 metric_configs
            devices = list(set(
                pr.get('device_name') for pr in results if pr.get('device_name')
            ))
            metric_configs = []
            seen_metrics = set()
            dim_ids = set()
            for pr in results:
                for dim in pr.get('dimensions', []):
                    did = dim.get('dimension_id')
                    if did is not None:
                        dim_ids.add(did)
            # 维度配置（score_unit / decimal_places / statistic_method）：具体用例视图
            # 用维度单位而非聚合单位；pass_rate/ratio/weighted_sum_ratio/weighted_wer
            # 与报告 all_metrics 同口径强制 unit='%'（前端只按 unit 格式化，不再猜量级）
            from shared.utils.percent_utils import PERCENT_SCALE_METHODS
            dim_cfg_by_id = {}
            if dim_ids:
                try:
                    from task_service.infrastructure.acl.evaluation_config_acl_repository import (
                        evaluation_config_acl_repository,
                    )
                    for _d in evaluation_config_acl_repository.list_dimensions_by_ids(list(dim_ids)):
                        dim_cfg_by_id[_d.get('id')] = _d
                except Exception:
                    pass
            dim_name_by_id = {
                cfg.get('id'): cfg.get('name')
                for cfg in dim_cfg_by_id.values()
                if isinstance(cfg, dict) and cfg.get('id') is not None
            }
            for pr in results:
                for dim in pr.get('dimensions', []):
                    if dim.get('name') and dim['name'] not in seen_metrics:
                        seen_metrics.add(dim['name'])
                        cfg = dim_cfg_by_id.get(dim.get('dimension_id')) or {}
                        statistic_method = cfg.get('statistic_method') or 'average'
                        score_unit = cfg.get('score_unit') or ''
                        unit = ('%' if statistic_method in PERCENT_SCALE_METHODS
                                else score_unit)
                        parent_id = cfg.get('parent_dimension_id')
                        metric_configs.append({
                            'code': dim['name'],
                            'name': dim['name'],
                            'unit': unit,
                            'score_unit': score_unit,
                            'statistic_method': statistic_method,
                            'decimal_places': cfg.get('decimal_places'),
                            'dimension_type': cfg.get('dimension_type'),
                            'parent_dimension_id': parent_id,
                            'parent_dimension_name': dim_name_by_id.get(parent_id),
                        })

            # 提取结果音频
            try:
                audio_types = {'audio_file', 'audio_stream', 'audio'}
                result_audio_fields = [
                    f for f in field_mapping.get('result', [])
                    if f.get('param_type') in audio_types
                ]

                if result_audio_fields:
                    for i, result in enumerate(results):
                        pr = results[i]
                        resource = pr.get('device_name') or pr.get('api_name') or f'result_{result.get("id")}'

                        algo_res = result.get('algorithm_result') or {}
                        r_data = result.get('result_data') or {}
                        if not isinstance(r_data, dict):
                            r_data = {}

                        combined_data = {**algo_res, **r_data}
                        device_audios = []

                        for field in result_audio_fields:
                            param_code = field.get('param_code') or field.get('source_param')
                            audio_data = combined_data.get(param_code)
                            if audio_data:
                                if isinstance(audio_data, str):
                                    raw_url = audio_data
                                elif isinstance(audio_data, dict):
                                    raw_url = audio_data.get('url') or audio_data.get('path', '')
                                else:
                                    raw_url = ''

                                if raw_url:
                                    try:
                                        from shared.infrastructure.config import BaseConfig
                                        # 取流走服务器（AUDIO_STREAM_VIA_GATEWAY=true）：回网关
                                        # 相对地址（浏览器带 JWT 经服务器转发取字节），不直连桶；
                                        # 否则回 OSS 预签名直连地址
                                        if BaseConfig.AUDIO_STREAM_VIA_GATEWAY:
                                            presigned = storage.build_download_url(raw_url)
                                        else:
                                            presigned = storage.get_url(raw_url, expires=3600)
                                    except Exception:
                                        presigned = raw_url
                                else:
                                    presigned = ''

                                device_audios.append({
                                    'url': presigned,
                                    'filename': audio_data.get('filename') if isinstance(audio_data, dict) else param_code,
                                    'param_code': param_code,
                                })

                        if device_audios:
                            result_audios[resource] = device_audios
            except Exception as e:
                logger.warning(f"构建 result_audios 失败: {e}")

            response_data = {
                "task_id": task_id,
                "case_id": str(case_id),
                "case_name": case_info.get('name', '未知用例') if case_info else "未知用例",
                "status": tc_dto.get('status'),
                "execution_status": tc_dto.get('execution_status'),
                "evaluation_status": tc_dto.get('evaluation_status'),
                "started_at": tc_dto.get('started_at'),
                "completed_at": tc_dto.get('completed_at'),
                "duration": tc_dto.get('duration'),
                "error_message": tc_dto.get('error_message'),
                "audio_list": audios_list,
                "reference_params": {},  # 由网关侧构建（需要 ReportDataBuilder）
                "algorithm_results": algorithm_results,
                "algorithm_type": algorithm_type,
                "devices": devices,
                "metric_configs": metric_configs,
                "field_mapping": field_mapping,
                "result_audios": result_audios,
                # 用例级执行目标（API/设备）：详情内逐目标对比
                "targets": raw.get('targets', []),
            }

            return {'success': True, 'message': '', 'data': response_data}
        except Exception as e:
            logger.error(f"获取用例详情失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def get_case_results(self, task_id: int, case_id) -> dict:
        """获取单个用例的执行结果。"""
        try:
            result = task_read_model.get_case_results(task_id, str(case_id))
            if result is None:
                return {'success': False, 'message': '未找到该任务关联的用例', 'data': None, 'code': 404}
            return {'success': True, 'message': '', 'data': result}
        except Exception as e:
            logger.error(f"获取用例结果失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    @staticmethod
    def _format_duration(secs: int) -> str:
        """格式化时长。"""
        if secs < 60:
            return f"{secs}秒"
        elif secs < 3600:
            m = secs // 60
            s = secs % 60
            return f"{m}分钟" + (f"{s}秒" if s > 0 else "")
        else:
            h = secs // 3600
            m = (secs % 3600) // 60
            return f"{h}小时" + (f"{m}分钟" if m > 0 else "")

    def _resolve_time_fields(self, row):
        """任务时间字段统一口径（详情/列表共用），返回三元组。

        (预计总时长, 预计完成时间, 已用时长)，均为展示串；未开始任务三者均为 None。

        口径按 **执行域状态** 判定（不看 Task.status 过渡态，否则重新评估会被当成未结束）：
        - 执行进行中（execution_status=running/queued）：已用按当前推算，预计完成走
          calculate_time_estimate（内部终态短路 + TTL 缓存，重跑不会放大成全量画像查询）；
        - 暂停：计时冻结在 updated_at，不做预估（否则暂停期间「已用」一直涨、「预计完成」一直漂）；
        - 执行已结束（completed/failed/stopped，含缺 completed_at 的历史数据）：
          时长定格在 completed_at / 最后更新时间，不再预估；
        - 评估域状态（evaluating/reevaluating…）不改变上述口径。
        """
        started_at = to_utc_naive(row.get('started_at'))
        if started_at is None:
            return None, None, None
        execution_status = row.get('execution_status') or row.get('status')
        completed_at = to_utc_naive(row.get('completed_at'))
        updated_at = to_utc_naive(row.get('updated_at'))

        if completed_at is not None:
            ended_at = completed_at
            elapsed_seconds = max(0.0, (ended_at - started_at).total_seconds())
        elif execution_status in _LIVE_EXECUTION_STATUSES:
            ended_at = None
            elapsed_seconds = max(0.0, (utcnow() - started_at).total_seconds())
        else:
            # 暂停 / 已结束但缺 completed_at：冻结在最后更新时间，避免持续增长
            ended_at = updated_at or started_at
            elapsed_seconds = max(0.0, (ended_at - started_at).total_seconds())

        used_time_str = self._format_duration(int(elapsed_seconds))
        if ended_at is not None:
            frozen_str = self._format_duration(int(elapsed_seconds))
            return (
                frozen_str,
                to_local_naive(ended_at).strftime(_DISPLAY_DATETIME_FORMAT),
                used_time_str,
            )

        try:
            from task_service.core.execution_engine import execution_engine

            estimate = execution_engine.event_manager.calculate_time_estimate(
                _TimeEstimateTask(row, started_at))
            return (
                self._format_duration(int(estimate.get('expected_total_time') or 0)),
                estimate.get('expected_complete_time'),
                used_time_str,
            )
        except Exception:
            logger.warning("任务 %s 时间预估失败", row.get('id'), exc_info=True)
            return None, None, used_time_str

    def _attach_list_time_estimate(self, items) -> None:
        """列表行补齐「预计总时长 / 预计完成时间」（与详情页同一口径）。

        逐行失败只影响该行（置 None → 前端「—」），不拖垮整页列表。
        """
        for item in items:
            try:
                expected_total, expected_complete, _ = self._resolve_time_fields(item)
            except Exception:
                logger.warning("任务 %s 列表时间字段计算失败", item.get('id'), exc_info=True)
                expected_total, expected_complete = None, None
            item['expected_total_time'] = expected_total
            item['expected_complete_time'] = expected_complete


def _merge_case_aux_entries(target, dim_rows, aux_params_map, resource, result_data=None):
    """把维度明细条目（带 dimension_name）合并进 algorithm_results（按 param_code 去重）。

    快照已有 algorithm_results 时，预提取通常只含设备/API 原始输出；「评估结果」
    维度明细块按 TRD api_raw_response 现算补齐。
    """
    if not dim_rows or not aux_params_map:
        return
    seen = {item.get('param_code') for item in target if isinstance(item, dict)}
    for entry in collect_dimension_aux_entries(
            aux_params_map, dim_rows, result_data, resource):
        code = entry.get('param_code')
        if code and code not in seen:
            target.append(entry)
            seen.add(code)


def _stamp_result_identity(entries, result):
    """给算法结果项补结果行身份（device_id/result_type）。

    algorithm_results 是同一用例下所有结果行扁平合并的：同一用例可绑定多台
    设备、同一设备可有 realtime/final 等多种结果类型。不带结果行身份时前端
    无法把指标归回来源设备与结果类型（多设备/多结果类型会混淆）。
    """
    device_id = result.get('device_id')
    result_type = result.get('result_type')
    for item in entries:
        if not isinstance(item, dict):
            continue
        if device_id is not None:
            item['device_id'] = device_id
        if result_type:
            item['result_type'] = result_type


def _normalize_audio_path_for_task(abs_path):
    """将音频文件的绝对路径转换为相对 STATIC_BASE_PATH 的相对路径。"""
    try:
        from task_service.config.config import Config
        _static_base = getattr(Config, 'STATIC_BASE_PATH', '')
    except Exception:
        _static_base = ''
    return normalize_audio_path(abs_path, _static_base)


# 模块级单例
task_query_service = TaskQueryService()
