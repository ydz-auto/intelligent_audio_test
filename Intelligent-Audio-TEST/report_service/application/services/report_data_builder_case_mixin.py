# -*- coding: utf-8 -*-
"""报告数据构建器 —— 用例数据组装 Mixin。

从 report_data_builder.py 拆分而来，承载：
- _build_case_basic_info / _build_case_metrics / _build_case_data: 用例级数据组装
- _get_reference_params: 参考参数读取（result_data / 独立列 / config 兼容）
"""
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from shared.infrastructure.user_context import capture_identity, run_with_identity
from shared.utils.number_utils import to_finite_float
from shared.utils.result_data_store import load_full_result_data
from shared.utils.testcase_helpers import select_adjusted_reference_params
from shared.domain.algorithm_result_builder import (
    build_algorithm_results_for_result,
    collect_dimension_aux_entries,
    apply_audio_file_fallback,
)

from report_service.application.services.report_helpers import (
    ReportHelpers, ReportLookupCache)
from report_service.application.services.report_utils import ReportUtils
from report_service.domain.services.aggregation_strategies import is_valid_dimension_value
from report_service.infrastructure.clients.grpc_clients import (
    _grpc_algo_get_reference_params_for_report,
    _grpc_get_dimension_params,
    _dim_id, _dim_name, _dim_type_and_parent,
)

logger = logging.getLogger(__name__)

# 用例级组装（每用例 5~10 次 gRPC：GetTestCaseDetail/GetAudio/Normalize/
# GetReferenceParams）串行时 646 条用例约 10 分钟，是报告生成耗时的大头之一。
# 该阶段只读、无共享写状态，按用例并发组装后按原顺序回填，安全且显著缩短耗时。
# 并发只放大对外部服务（task/algorithm/audio）的读 QPS，不额外留存大对象；
# 内存敏感或下游吃紧时可设为 1 回退串行。
_CASE_BUILD_CONCURRENCY = max(
    int(os.getenv('REPORT_CASE_BUILD_CONCURRENCY', '4')), 1)

# 结果文件（result_data.json）逐对象从 COS 读取：真实任务实测单对象约 1~2s、
# 偶发 20s+ 抖动，204 条串行读即 ~12 分钟（task 494 实测 prepare_data 749s）。
# 读取只读、无共享写状态，按对象有界并发后压缩到 1/N；单份结果 JSON 仅几十 KB，
# 并发只多出 N 份小对象，不涉及原始响应/音频大对象，内存影响可忽略。
_RESULT_FILE_READ_CONCURRENCY = max(
    int(os.getenv('REPORT_RESULT_FILE_READ_CONCURRENCY', '8')), 1)


def _obj_get(obj, key, default=None):
    """兼容 dict 与 ORM/DTO 两种对象取值。"""
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _average_round_value(values):
    """逐轮维度值算术平均（无有效样本返回 None）。

    与 ``ReportHelpers.extract_dimension_values`` 的逐轮回退同口径，用于整体评估
    空提交（round_number=NULL 行 value 为空）时兜底，避免报告整列显示「—」。
    """
    if not values:
        return None
    return round(sum(values) / len(values), 4)


class ReportDataCaseMixin:
    """用例级数据组装：基本信息、指标列表、参考参数。"""

    @staticmethod
    def _build_case_basic_info(tc, results, task, aux_params_map=None, dim_results_map=None,
                               aux_entries_by_result=None, lookup_cache=None,
                               result_data_by_id=None):
        """构建用例基本信息。"""
        case_results = results

        audios_list = ReportHelpers._build_audios_list(
            tc, mode='task', lookup_cache=lookup_cache)
        reference_params_dict = ReportDataCaseMixin._get_reference_params(
            tc, case_results, result_data_by_id=result_data_by_id)

        tc_id = tc.get('id') if isinstance(tc, dict) else tc.id
        tc_name = tc.get('name') if isinstance(tc, dict) else tc.name
        tc_desc = (tc.get('description') if isinstance(tc, dict) else tc.description) or ""
        group = tc.get('group') if isinstance(tc, dict) else getattr(tc, 'group', None)
        category = (group.get('name') if isinstance(group, dict) else getattr(group, 'name', None)) if group else "未分类"
        tc_tags = (tc.get('tags') if isinstance(tc, dict) else getattr(tc, 'tags', [])) or []
        # gRPC 契约 tags 为字符串名列表（INT-2100 路线 A），兼容 dict/ORM tag 对象
        tag_names = [
            t if isinstance(t, str) else (t.get('name') if isinstance(t, dict) else getattr(t, 'name', None))
            for t in tc_tags
        ]
        tc_algo_type = tc.get('algorithm_type') if isinstance(tc, dict) else getattr(tc, 'algorithm_type', None)

        case_obj = {
            "id": tc_id,
            "name": tc_name,
            "description": tc_desc,
            "category": category,
            "tags": [{"name": name} for name in tag_names if name],
            "metrics": [],
            "results": [],
            "audios": audios_list,
            "reference_params": reference_params_dict,
            "algorithm_results": [],
            "algorithm_type": tc_algo_type,
            "logs": "\n".join([(r.get('error_message') if isinstance(r, dict) else r.error_message) for r in case_results if (r.get('error_message') if isinstance(r, dict) else r.error_message)])
        }

        # 设备输出声明按算法类型取一次（只用于轮内子键类型/展示名解析）
        device_output_fields_cache = {}

        for result in case_results:
            resource = ReportHelpers.get_resource_name(result, task, use_time_prefix=False)

            case_obj["results"].append({
                "resource": resource,
                "result_type": ReportHelpers.resolve_result_type(result, resource),
                **ReportHelpers.build_result_info(result),
            })

            r_id = result.get('id') if isinstance(result, dict) else result.id
            result_dims = dim_results_map.get(r_id, []) if dim_results_map else []

            # 优先读取预提取的 algorithm_results（存在 result_data 里）
            result_data_raw = result.get('result_data') if isinstance(result, dict) else result.result_data
            result_data_path = result.get('result_data_path') if isinstance(result, dict) else getattr(result, 'result_data_path', None)
            # 同一次用例组装内复用已加载的全量结果数据（每条结果只读一次存储）
            if result_data_by_id is not None and r_id in result_data_by_id:
                result_data = result_data_by_id[r_id]
            else:
                result_data = load_full_result_data(result_data_raw, result_data_path)
            if not isinstance(result_data, dict):
                result_data = None

            snapshot = result_data.get('algorithm_results') if result_data else None
            if snapshot:
                # 多轮场景为快照注入轮次标记（快照预提取时不感知轮次）
                ReportDataCaseMixin._inject_snapshot_round_markers(
                    snapshot, result_dims, aux_params_map
                )
                case_obj["algorithm_results"].extend(snapshot)
                # 快照预提取通常只含设备/API 原始输出（dimension_name 为空），
                # 维度明细块（评估结果）缺失时按 TRD api_raw_response 补充提取
                ReportDataCaseMixin._merge_aux_entries(
                    case_obj["algorithm_results"],
                    (aux_entries_by_result or {}).get(r_id, []),
                )
                continue

            # 快照为空时回退到实时提取（兼容旧数据）
            algo_res = result.get('algorithm_result') if isinstance(result, dict) else result.algorithm_result

            if algo_res or result_data:
                algorithm_type = tc_algo_type or ''
                # INT-1757（C6b）：输出声明按结果所属 API 实例作用域取
                # （result.api_id；设备/E2E 结果无该值 → 算法级默认）
                result_api_id = (result.get('api_id') if isinstance(result, dict)
                                 else getattr(result, 'api_id', None))
                # 获取 output_fields（通过 gRPC 调 algorithm_service）
                output_fields = []
                device_output_fields = []
                if algorithm_type:
                    try:
                        from shared.clients.grpc_clients import (
                            algo_get_output_fields,
                            algo_get_device_output_fields,
                        )
                        # INT-1757（C6b）：输出声明按结果所属 API 实例作用域取
                        output_fields = algo_get_output_fields(
                            algorithm_type, api_id=result_api_id) or []
                        if algorithm_type not in device_output_fields_cache:
                            device_output_fields_cache[algorithm_type] = (
                                algo_get_device_output_fields(algorithm_type) or []
                            )
                        device_output_fields = device_output_fields_cache[algorithm_type]
                    except Exception:
                        pass

                case_obj["algorithm_results"].extend(
                    build_algorithm_results_for_result(
                        result, resource, algo_res, result_data,
                        aux_params_map, result_dims,
                        output_fields, algorithm_type,
                        device_output_fields=device_output_fields,
                    )
                )
                # 轻量维度行不含 api_raw_response，实时提取拿不到 aux 明细时，
                # 用带 body 的逐块提取结果补全维度明细块（按 param_code 去重）
                ReportDataCaseMixin._merge_aux_entries(
                    case_obj["algorithm_results"],
                    (aux_entries_by_result or {}).get(r_id, []),
                )

        # ai_wav 空值回退 wav_path：无录屏驱动把 AI 音频塞进 wav_path
        apply_audio_file_fallback(case_obj["algorithm_results"])

        return case_obj

    @staticmethod
    def _merge_aux_entries(target, aux_entries):
        """把 aux 维度明细条目合并进 algorithm_results（按 param_code 去重）。"""
        if not aux_entries:
            return
        seen = {
            item.get('param_code')
            for item in target
            if isinstance(item, dict)
        }
        for entry in aux_entries:
            code = entry.get('param_code')
            if code and code not in seen:
                target.append(entry)
                seen.add(code)

    @staticmethod
    def _inject_snapshot_round_markers(snapshot, result_dims, aux_params_map):
        """多轮场景为快照 algorithm_results 注入轮次标记（幂等）。

        快照在任务执行时预提取，不感知轮次；此处按维度结果行的 round_number
        为 param_code 追加 @round:N / @overall 后缀，已带标记的项跳过。
        """
        is_multi_round = any(
            _obj_get(dr, 'round_number') is not None for dr in result_dims or []
        )
        if not is_multi_round:
            return

        # dimension_id -> 首个 round_number
        dim_id_to_round = {}
        for dr in result_dims:
            dim_id = _obj_get(dr, 'dimension_id')
            rn = _obj_get(dr, 'round_number')
            if dim_id is not None and dim_id not in dim_id_to_round:
                dim_id_to_round[dim_id] = rn

        # param_code -> dimension_id
        param_to_dim_id = {}
        for _did, aux_list in (aux_params_map or {}).items():
            for aux_info in aux_list:
                param_code = _obj_get(aux_info.get('param'), 'param_code')
                if param_code:
                    param_to_dim_id[param_code] = _did

        for item in snapshot:
            if not isinstance(item, dict):
                continue
            pc = item.get('param_code') or item.get('paramCode') or ''
            # 已带轮次标记的跳过
            if '@round:' in pc or '@overall' in pc:
                continue
            if not item.get('dimension_name'):
                continue
            did = param_to_dim_id.get(pc)
            rn = dim_id_to_round.get(did)
            if rn is not None:
                new_pc = f'{pc}@round:{rn + 1}'
                item['param_code'] = new_pc
                if 'paramCode' in item:
                    item['paramCode'] = new_pc
                item['label'] = f'{pc} (第{rn + 1}轮)'
                item['round_number'] = rn + 1
                if 'roundNumber' in item:
                    item['roundNumber'] = rn + 1
            else:
                new_pc = f'{pc}@overall'
                item['param_code'] = new_pc
                if 'paramCode' in item:
                    item['paramCode'] = new_pc
                item['label'] = f'{pc} (整体)'

    @staticmethod
    def _build_case_metrics(tc, results, all_dimensions, dim_results_map, task,
                            result_data_by_id=None):
        """构建用例指标数据，返回 metrics_list。

        直接按维度结果行构建指标并保留 round_number；多轮场景 metric key
        追加 @overall / @round:N 后缀（与任务详情前端 isMultiRound 判断一致）。
        """
        resource_metrics_map = {}
        dim_by_id = {_dim_id(d): d for d in all_dimensions if _dim_id(d) is not None}
        dim_id_to_name = {did: _dim_name(d) for did, d in dim_by_id.items()}
        dim_by_name = {_dim_name(d): d for d in all_dimensions if _dim_name(d) is not None}
        dim_name_set = {_dim_name(d) for d in all_dimensions}

        for result in results:
            resource = ReportHelpers.get_resource_name(result, task, use_time_prefix=False)
            r_id = result.get('id') if isinstance(result, dict) else result.id
            result_dims = dim_results_map.get(r_id, []) if dim_results_map else []

            # 多轮检测：存在任意非 None round_number 即多轮
            is_multi_round = any(
                _obj_get(dr, 'round_number') is not None for dr in result_dims
            )

            # 整体口径兜底数据（优先级：维度行 overall 值 → aggregated → 逐轮算术平均）：
            # aggregated 由评估侧 RoundAggregator 写入 algorithm_result，整体评估空提交时
            # 维度行（round_number=NULL）可能是 score=0 / value=NULL，不能直接展示。
            aggregated_overall = ReportUtils.extract_aggregated_overall(result)
            round_values_by_dim = {}
            for dr in result_dims:
                if _obj_get(dr, 'round_number') is None:
                    continue
                round_dim_name = _obj_get(dr, 'dimension_name')
                round_value = to_finite_float(_obj_get(dr, 'dimension_value'))
                if round_dim_name and round_value is not None and is_valid_dimension_value(
                        round_value, dim_by_name.get(round_dim_name)):
                    round_values_by_dim.setdefault(round_dim_name, []).append(round_value)

            # 从 result_data 补充 eval_data 中的维度值
            result_data_raw = result.get('result_data') if isinstance(result, dict) else result.result_data
            result_data_path = result.get('result_data_path') if isinstance(result, dict) else getattr(result, 'result_data_path', None)
            if result_data_by_id is not None and r_id in result_data_by_id:
                result_data = result_data_by_id[r_id]
            else:
                result_data = load_full_result_data(result_data_raw, result_data_path)
            eval_data_dim_values = {}
            if result_data and isinstance(result_data, dict):
                eval_data = result_data.get('evaluation_data') or result_data.get('eval_data') or {}
                if isinstance(eval_data, dict):
                    for eval_key, eval_val in eval_data.items():
                        # 只合并属于维度名称的键，跳过 aux 辅助参数
                        if eval_key in dim_name_set:
                            eval_data_dim_values[eval_key] = eval_val

            resource_metrics = []
            seen_dim_names = set()
            for dr in result_dims:
                dim_name = _obj_get(dr, 'dimension_name')
                dim_value = _obj_get(dr, 'dimension_value')
                seen_dim_names.add(dim_name)
                if dim_value is None and dim_name in eval_data_dim_values:
                    dim_value = eval_data_dim_values[dim_name]
                if dim_value is None and dim_name in aggregated_overall:
                    dim_value = aggregated_overall[dim_name]
                if dim_value is None:
                    dim_value = _average_round_value(round_values_by_dim.get(dim_name))

                dim_obj = dim_by_id.get(_obj_get(dr, 'dimension_id'))
                if dim_obj is None and dim_name is not None:
                    dim_obj = dim_by_name.get(dim_name)

                # 超出维度有效值范围（result_min/result_max）按缺失处理
                if dim_value is not None and not is_valid_dimension_value(dim_value, dim_obj):
                    dim_value = None

                rn = _obj_get(dr, 'round_number')
                # 多轮场景：构建带轮次后缀的 metric key
                if is_multi_round:
                    metric_key = f"{dim_name}@overall" if rn is None else f"{dim_name}@round:{rn + 1}"
                else:
                    metric_key = dim_name

                dim_type, parent_dim_id = _dim_type_and_parent(dim_obj) if dim_obj else ('main', None)
                resource_metrics.append({
                    "id": _dim_id(dim_obj) if dim_obj else None,
                    "metric": metric_key,
                    "value": dim_value,
                    "round_number": rn,
                    "dimension_type": dim_type,
                    "parent_dimension_id": parent_dim_id,
                    "parent_dimension_name": dim_id_to_name.get(parent_dim_id) if parent_dim_id else None,
                })

            # 补充 eval_data 中存在但维度结果行缺失的维度
            for dim_name, dim_value in eval_data_dim_values.items():
                if dim_name in seen_dim_names or dim_value is None:
                    continue
                dim_obj = dim_by_name.get(dim_name)
                if not is_valid_dimension_value(dim_value, dim_obj):
                    continue
                dim_type, parent_dim_id = _dim_type_and_parent(dim_obj) if dim_obj else ('main', None)
                resource_metrics.append({
                    "id": _dim_id(dim_obj) if dim_obj else None,
                    "metric": dim_name,
                    "value": dim_value,
                    "round_number": None,
                    "dimension_type": dim_type,
                    "parent_dimension_id": parent_dim_id,
                    "parent_dimension_name": dim_id_to_name.get(parent_dim_id) if parent_dim_id else None,
                })

            # 整体聚合值存在但维度结果行整体缺失（整体评估空提交/无整体行）→ 补 @overall 指标
            for dim_name, dim_value in aggregated_overall.items():
                if dim_name not in dim_name_set or dim_value is None:
                    continue
                dim_obj = dim_by_name.get(dim_name)
                if not is_valid_dimension_value(dim_value, dim_obj):
                    continue
                metric_key = f"{dim_name}@overall" if is_multi_round else dim_name
                if any(m.get('metric') == metric_key for m in resource_metrics):
                    continue
                dim_type, parent_dim_id = _dim_type_and_parent(dim_obj) if dim_obj else ('main', None)
                resource_metrics.append({
                    "id": _dim_id(dim_obj) if dim_obj else None,
                    "metric": metric_key,
                    "value": dim_value,
                    "round_number": None,
                    "dimension_type": dim_type,
                    "parent_dimension_id": parent_dim_id,
                    "parent_dimension_name": dim_id_to_name.get(parent_dim_id) if parent_dim_id else None,
                })

            if resource_metrics:
                if resource in resource_metrics_map:
                    resource_metrics_map[resource].extend(resource_metrics)
                else:
                    resource_metrics_map[resource] = resource_metrics

        metrics_list = []
        for resource, metrics_data in resource_metrics_map.items():
            # 按 metric key 去重：已有非 None 值则不用 None 覆盖
            deduped = {}
            for m in metrics_data:
                key = m.get('metric')
                if key not in deduped:
                    deduped[key] = m
                elif m.get('value') is not None and deduped[key].get('value') is None:
                    deduped[key] = m
            metrics_list.append({
                "resource": resource,
                "metrics": list(deduped.values())
            })

        return metrics_list

    @staticmethod
    def _get_aux_params_batch(dim_ids, dim_id_to_name=None):
        """批量查询维度的 aux output 参数（visible_in_report=True）。

        通过 gRPC 逐维度查询 EvaluationDimensionParam，筛选 output_role='aux'
        且 visible_in_report=True 的参数。GetDimensionParams 不下发 dimension_name，
        由调用方传 dimension_id → 维度名 映射补齐（前端「评估结果」按维度分组依赖它）。

        返回 {dimension_id: [{param: dict, dimension_name: str}, ...]} 映射。
        """
        if not dim_ids:
            return {}
        dim_id_to_name = dim_id_to_name or {}
        aux_map = {}
        for dim_id in dim_ids:
            try:
                params = _grpc_get_dimension_params(dim_id)
                if not params:
                    continue
                for p in params:
                    if not isinstance(p, dict):
                        continue
                    if p.get('param_direction') != 'output':
                        continue
                    if p.get('output_role') != 'aux':
                        continue
                    if not p.get('visible_in_report'):
                        continue
                    dim_name = dim_id_to_name.get(dim_id) or p.get('dimension_name') or ''
                    if dim_id not in aux_map:
                        aux_map[dim_id] = []
                    aux_map[dim_id].append({
                        'param': p,
                        'dimension_name': dim_name,
                    })
            except Exception:
                continue
        return aux_map

    @staticmethod
    def _load_aux_params_map(all_dimensions, dim_results_map):
        """批量查询 aux 参数（维度名由 all_dimensions 补齐）。"""
        all_dim_ids = set()
        for drs in (dim_results_map.values() if dim_results_map else []):
            for dr in drs:
                dim_id = dr.get('dimension_id') if isinstance(dr, dict) else getattr(dr, 'dimension_id', None)
                if dim_id is not None:
                    all_dim_ids.add(dim_id)
        dim_id_to_name = {_dim_id(d): _dim_name(d) for d in (all_dimensions or [])}
        return ReportDataCaseMixin._get_aux_params_batch(
            list(all_dim_ids), dim_id_to_name)

    @staticmethod
    def _build_aux_lookup(results, task):
        """构建 aux 提取所需的 result_id -> 结果数据 / 资源名 映射。"""
        resource_by_id = {
            (r.get('id') if isinstance(r, dict) else r.id):
                ReportHelpers.get_resource_name(r, task, use_time_prefix=False)
            for r in results
        }

        items = []
        for r in results:
            rid = r.get('id') if isinstance(r, dict) else r.id
            rd_raw = r.get('result_data') if isinstance(r, dict) else r.result_data
            rd_path = (r.get('result_data_path') if isinstance(r, dict)
                       else getattr(r, 'result_data_path', None))
            items.append((rid, rd_raw, rd_path))

        def _load(item):
            rid, rd_raw, rd_path = item
            try:
                return rid, load_full_result_data(rd_raw, rd_path)
            except Exception:
                logger.warning('加载结果文件失败 result_id=%s', rid, exc_info=True)
                return rid, None

        data_by_id = {}
        concurrency = min(_RESULT_FILE_READ_CONCURRENCY, len(items))
        if concurrency <= 1:
            loaded = [_load(item) for item in items]
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                loaded = list(pool.map(_load, items))
        for rid, rd in loaded:
            data_by_id[rid] = rd if isinstance(rd, dict) else None
        return data_by_id, resource_by_id

    @staticmethod
    def _extract_aux_entries_batch(results, task, aux_params_map, aux_lookup=None):
        """逐块拉取带 body 的维度结果，块内提取 aux 参数条目（评估结果明细块）。

        返回 {result_id: [entry, ...]}；原始响应块内即弃，峰值仅与单块相关
        （INT-2381：不整份 body map 常驻）。
        """
        if not results or not aux_params_map:
            return {}
        from report_service.infrastructure.clients.grpc_clients import (
            _grpc_iter_dimension_results_with_body,
        )
        result_ids = [
            (r.get('id') if isinstance(r, dict) else r.id) for r in results
        ]
        result_ids = [rid for rid in result_ids if rid is not None]
        if not result_ids:
            return {}

        data_by_id, resource_by_id = (
            aux_lookup if aux_lookup is not None
            else ReportDataCaseMixin._build_aux_lookup(results, task)
        )

        entries_by_result = {}
        try:
            for chunk_map, _coverage in _grpc_iter_dimension_results_with_body(result_ids):
                for rid, rows in (chunk_map or {}).items():
                    if not rows:
                        continue
                    entries = collect_dimension_aux_entries(
                        aux_params_map, rows, data_by_id.get(rid),
                        resource_by_id.get(rid, ''))
                    if entries:
                        entries_by_result[rid] = entries
        except Exception:
            # 明细提取失败不影响报告主链路（快照/实时结果仍可展示）
            return {}
        return entries_by_result

    @staticmethod
    def _build_case_data(test_cases, results, all_dimensions, dim_results_map, task,
                         aux_params_map=None, aux_entries_by_result=None,
                         result_data_by_id=None):
        results_by_case = {}
        for result in results:
            tc_id = result.get('test_case_id') if isinstance(result, dict) else result.test_case_id
            if tc_id not in results_by_case:
                results_by_case[tc_id] = []
            results_by_case[tc_id].append(result)

        # 批量查询 aux 参数（维度名由 all_dimensions 补齐，GetDimensionParams 不下发）
        if aux_params_map is None:
            aux_params_map = ReportDataCaseMixin._load_aux_params_map(
                all_dimensions, dim_results_map)

        # 维度明细块（评估结果）补充提取：逐块拉取带 body 的维度结果，块内提取
        # aux 参数条目后即弃原始响应（INT-2381 内存约束），供快照/实时路径合并
        # aux_entries_by_result 非 None 时表示同一批 body 已在加权聚合拉取时提取，
        # 不再重复全量拉取。
        if aux_entries_by_result is None:
            aux_entries_by_result = ReportDataCaseMixin._extract_aux_entries_batch(
                results, task, aux_params_map)

        # 生成级只读查询缓存：音频/播放设备/算法参数按唯一 id 批量预取一次，
        # 避免逐用例重复调用 audio/device/algorithm 服务
        # （真实大任务实测 GetAudio / NormalizeAlgorithmParams 各 1300+ 次）。
        lookup_cache = ReportLookupCache.from_test_cases(test_cases, mode='task')

        def _build_one(test_case):
            tc_id = test_case.get('id') if isinstance(test_case, dict) else test_case.id
            case_results = results_by_case.get(tc_id, [])

            # 每条结果的全量数据只读一次存储，同一用例内复用给
            # 基本信息 / 指标 / 参考参数三处（此前各读一次）。
            case_result_data = {}
            for result in case_results:
                rid = result.get('id') if isinstance(result, dict) else result.id
                if result_data_by_id is not None and rid in result_data_by_id:
                    case_result_data[rid] = result_data_by_id[rid]
                    continue
                rd_raw = result.get('result_data') if isinstance(result, dict) else result.result_data
                rd_path = (result.get('result_data_path') if isinstance(result, dict)
                           else getattr(result, 'result_data_path', None))
                case_result_data[rid] = load_full_result_data(rd_raw, rd_path)

            case_obj = ReportDataCaseMixin._build_case_basic_info(
                test_case, case_results, task,
                aux_params_map=aux_params_map, dim_results_map=dim_results_map,
                aux_entries_by_result=aux_entries_by_result,
                lookup_cache=lookup_cache, result_data_by_id=case_result_data,
            )

            case_obj["metrics"] = ReportDataCaseMixin._build_case_metrics(
                test_case, case_results, all_dimensions, dim_results_map, task,
                result_data_by_id=case_result_data,
            )
            return case_obj

        concurrency = min(_CASE_BUILD_CONCURRENCY, len(test_cases))
        if concurrency <= 1:
            cases = [_build_one(tc) for tc in test_cases]
        else:
            # 身份（x-user-id）不随线程传播，显式带入每个用例组装任务（INT-1572）
            identity = capture_identity()
            ordered = [None] * len(test_cases)
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = [
                    (idx, pool.submit(run_with_identity, identity, _build_one, tc))
                    for idx, tc in enumerate(test_cases)
                ]
                for idx, future in futures:
                    ordered[idx] = future.result()
            cases = ordered

        return cases

    @staticmethod
    def _has_reference_params_input(reference_params_col):
        """判断参考参数入参是否真的携带可解析的参考参数，避免空参调远端。"""
        if not reference_params_col:
            return False
        if isinstance(reference_params_col, dict):
            if reference_params_col.get('reference_params'):
                return True
            if (reference_params_col.get('reference_params_path')
                    or reference_params_col.get('referenceParamsPath')):
                return True
            rounds = reference_params_col.get('rounds')
            if isinstance(rounds, list):
                if any(
                    isinstance(round_item, dict)
                    and (round_item.get('reference_params_path')
                         or round_item.get('referenceParamsPath'))
                    for round_item in rounds
                ):
                    return True
            # 带 rounds / reference_params 结构但无任何参考参数路径 → 空参数
            if 'rounds' in reference_params_col or \
                    'reference_params' in reference_params_col:
                return False
            # 其他非空参数映射（如已展开的参考参数字典）视为携带参考参数
            return True
        if isinstance(reference_params_col, list):
            return any(
                not isinstance(item, dict)
                or item.get('code') is not None
                or item.get('reference_params_path')
                or item.get('referenceParamsPath')
                for item in reference_params_col
            )
        return True

    @staticmethod
    def _fetch_reference_params_for_report(reference_params_col):
        """获取报告参考参数。

        空参直接返回 {}（不调远端）；algorithm_service 不可达/返回非法时
        降级为空并记日志，不能阻塞报告构建。
        """
        if not ReportDataCaseMixin._has_reference_params_input(
                reference_params_col):
            return {}
        try:
            params = _grpc_algo_get_reference_params_for_report(
                reference_params_col)
        except Exception as exc:
            logger.warning(
                '获取报告参考参数失败，降级为空继续构建报告: %s', exc)
            return {}
        return params if isinstance(params, dict) else {}

    @staticmethod
    def _get_reference_params(test_case, case_results, result_data_by_id=None):
        # 多设备参考：逐结果取「该设备/结果类型对齐后的参考」并按设备稳定键分组，
        # 不再只取首个非空结果（否则多设备用例只有第一台设备的参考生效）；
        # 分组键不使用展示名，避免设备改名后参考与资源对不上。
        adjusted_by_device = {}
        for result in case_results:
            r_id = result.get('id') if isinstance(result, dict) else result.id
            if result_data_by_id is not None and r_id in result_data_by_id:
                result_data = result_data_by_id[r_id]
            else:
                result_data_raw = result.get('result_data') if isinstance(result, dict) else result.result_data
                result_data_path = result.get('result_data_path') if isinstance(result, dict) else getattr(result, 'result_data_path', None)
                result_data = load_full_result_data(result_data_raw, result_data_path)
            if not (result_data and isinstance(result_data, dict)):
                continue
            result_type = result.get('result_type') if isinstance(result, dict) else getattr(result, 'result_type', None)
            device_id = result.get('device_id') if isinstance(result, dict) else getattr(result, 'device_id', None)
            refs = select_adjusted_reference_params(
                result_data, result_type=result_type, device_id=device_id)
            if not refs:
                continue
            resource_key = ReportHelpers.get_device_resource_key(result)
            adjusted_by_device.setdefault(resource_key, []).extend(refs)

        if adjusted_by_device:
            if len(adjusted_by_device) == 1:
                return ReportDataCaseMixin._fetch_reference_params_for_report(
                    {'reference_params': next(iter(adjusted_by_device.values()))})
            # 多设备：每台设备的参考单独保留在 __by_device__，同时把各设备参数并回顶层
            # 兼容既有单参数字典读取（前端 toParamDict 会保留该结构）。
            by_device = {}
            merged = {}
            for resource_key, refs in adjusted_by_device.items():
                params = ReportDataCaseMixin._fetch_reference_params_for_report(
                    {'reference_params': refs})
                if not params:
                    continue
                by_device[resource_key] = params
                for code, info in params.items():
                    merged.setdefault(code, info)
            if merged:
                merged['__by_device__'] = by_device
                return merged

        # 优先从独立列读取，兼容旧 config
        ref_col = getattr(test_case, 'reference_params', None) if not isinstance(test_case, dict) else test_case.get('reference_params')
        if ReportDataCaseMixin._has_reference_params_input(ref_col):
            return ReportDataCaseMixin._fetch_reference_params_for_report(ref_col)
        config_for_ref = (test_case.get('config') if isinstance(test_case, dict)
                          else getattr(test_case, 'config', None))
        if ReportDataCaseMixin._has_reference_params_input(config_for_ref):
            return ReportDataCaseMixin._fetch_reference_params_for_report(
                config_for_ref)
        return {}
