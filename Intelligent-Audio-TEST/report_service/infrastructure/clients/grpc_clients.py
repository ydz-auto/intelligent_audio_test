# -*- coding: utf-8 -*-
"""report_service gRPC 客户端辅助函数集合

集中管理报告生成引擎所需的全部跨服务 gRPC 查询函数。
report_service 自成体系，不依赖 api_gateway 任何模块，所有跨服务数据
均通过 shared.clients.grpc_clients 提供的 stub 直接调用。

涉及的服务及 stub：
- task_service.TaskDataService           —— get_task_data_service_stub
- task_service.TestCaseConfigService     —— get_testcase_config_service_stub
- task_service.TagConfigService          —— get_tag_config_service_stub
- task_service.AlgorithmConfigService    —— get_algorithm_config_service_stub
- evaluation_service.EvaluationDataService —— get_evaluation_data_service_stub
- evaluation_service.EvaluationConfigService —— get_evaluation_config_service_stub
- device_service.DeviceConfigService     —— get_device_config_service_stub
- device_service.PlaybackConfigService   —— get_playback_config_service_stub
- audio_service.AudioConfigService       —— get_audio_config_service_stub
- api_test_service.APITestService         —— get_api_test_service_stub

约定：
- 所有 gRPC helper 函数均以 _grpc_ 前缀命名，保持与历史调用方一致。
- 查询失败（异常或 success=False）返回空集合或 None，不抛异常。
- 延迟导入 stub / proto，避免模块加载期循环依赖。
- 使用 shared.utils.grpc_json.loads 进行 JSON 反序列化。

DDD 迁移（2026-08-08）：跨服务 gRPC 逻辑迁入 infrastructure/acl/ 下的
ACL 仓储，返回 dataclass DTO（经 dict_to_dto / dict_list_to_dto 转换）。
本模块的 _grpc_* 函数保留为历史调用方的兼容层，委托 ACL 仓储并通过
shared.utils.dto_utils.dto_to_dict 还原为 dict，签名与返回值不变。
"""

import logging as _logging

from report_service.infrastructure.acl import (
    AlgorithmConfigAclRepositoryImpl as _AlgoImpl,
    ApiTestAclRepositoryImpl as _ApiImpl,
    AudioConfigAclRepositoryImpl as _AudioImpl,
    DeviceConfigAclRepositoryImpl as _DeviceImpl,
    EvaluationConfigAclRepositoryImpl as _EvalCfgImpl,
    EvaluationDataAclRepositoryImpl as _EvalDataImpl,
    PlaybackConfigAclRepositoryImpl as _PlaybackImpl,
    TagConfigAclRepositoryImpl as _TagImpl,
    TaskDataAclRepositoryImpl as _TaskDataImpl,
    TaskMergeRelationAclRepositoryImpl as _MergeImpl,
    TestCaseConfigAclRepositoryImpl as _TestCaseImpl,
)
from shared.utils.dto_utils import dto_to_dict as _dto_to_dict

_logger = _logging.getLogger(__name__)

# ACL 仓储单例
_task_data = _TaskDataImpl()
_eval_data = _EvalDataImpl()
_eval_cfg = _EvalCfgImpl()
_algo = _AlgoImpl()
_testcase = _TestCaseImpl()
_tag = _TagImpl()
_device = _DeviceImpl()
_playback = _PlaybackImpl()
_audio = _AudioImpl()
_api = _ApiImpl()
_merge = _MergeImpl()


# ======================================================================
# TaskDataService —— task 关联数据查询
# ======================================================================

def _grpc_get_task_devices(task_id):
    """通过 gRPC (task_service.TaskDataService) 查询 task 关联设备，返回 list[dict]。"""
    return [_dto_to_dict(d) for d in _task_data.get_task_devices(task_id)]


def _grpc_get_task_apis(task_id):
    """通过 gRPC (task_service.TaskDataService) 查询 task 关联 API，返回 list[dict]。"""
    return [_dto_to_dict(d) for d in _task_data.get_task_apis(task_id)]


def _grpc_get_tasks_by_ids(task_ids):
    """通过 gRPC (task_service.TaskDataService) 批量查询 Task，返回 list[dict]。"""
    return [_dto_to_dict(d) for d in _task_data.get_tasks_by_ids(task_ids)]


def _is_removed_result(item):
    """结果是否已逻辑剔除（INT-305：excluded=true 或 deleted=true）。

    报告只统计有效结果：被删用例的结果（excluded）、用例库软删联动的结果
    （deleted）都不进入报告统计、对比与明细。
    """
    if not isinstance(item, dict):
        return False
    return bool(item.get('excluded')) or bool(item.get('deleted'))


def _drop_removed_results(items):
    """剔除 excluded / deleted 的 TestResult，保证报告侧统一口径。"""
    return [it for it in (items or []) if not _is_removed_result(it)]


def _grpc_get_test_results_by_task_ids(task_ids):
    """通过 gRPC (task_service.TaskDataService) 按 task_id 批量查询 TestResult，返回 list[dict]。

    INT-305：剔除 excluded=true / deleted=true 的结果（重跑/重提取旧结果、
    被删用例结果），避免旧行与新行在报告统计/对比里重复计数。
    """
    return _drop_removed_results(
        [_dto_to_dict(d) for d in _task_data.get_test_results_by_task_ids(task_ids)]
    )


def _grpc_get_cherry_pick_relations(cherry_pick_task_id):
    """通过 gRPC (task_service.TaskDataService) 查询挑选合并关系（INT-339）。

    返回 list[dict]（result_id + 溯源快照）；查询失败返回空列表（对齐 _grpc_*
    容错约定，调用方按「非挑选合并容器」回落普通链路）。
    """
    from shared.clients.grpc_clients import get_cherry_pick_relations as _get_relations
    try:
        payload = _get_relations(cherry_pick_task_id)
        return payload.get('items', []) or [] if isinstance(payload, dict) else []
    except Exception as _e:
        _logger.warning("_grpc_get_cherry_pick_relations failed: %s", _e)
        return []


def _grpc_get_test_results_by_ids(result_ids):
    """通过 gRPC (task_service.TaskDataService) 按 result_id 批量查询 TestResult（INT-339）。

    INT-305：软删除（excluded=true）结果不得进入报告/统计/对比，与列表读模型
    （excluded=false）同口径，否则被删/重提取替换的旧结果仍会混入统计与对比。
    用例库软删联动的 deleted=true 结果同样剔除。
    """
    items = []
    for rid in result_ids or []:
        item = _grpc_get_test_result_by_id(rid)
        if item is not None:
            items.append(item)
    return items


def _grpc_get_test_result_by_id(result_id):
    """通过 gRPC (task_service.TaskDataService) 按 ID 查询单个 TestResult，返回 dict 或 None。

    INT-305：excluded=true / deleted=true 的结果视为不存在（返回 None），
    与列表读模型同口径，避免单条取数绕开报告侧过滤。
    """
    dto = _task_data.get_test_result_by_id(result_id)
    if dto is None:
        return None
    item = _dto_to_dict(dto)
    return None if _is_removed_result(item) else item


def _grpc_get_task_case_ids(task_id):
    """通过 gRPC (task_service.TaskDataService) 查询 task 关联的 test_case_id 列表。"""
    return [_dto_to_dict(d) for d in _task_data.get_task_case_ids(task_id)]


def _grpc_get_task_case_ids_batch(task_ids):
    """通过 gRPC 批量查询多个 task 关联的 test_case_id 列表。"""
    return [_dto_to_dict(d) for d in _task_data.get_task_case_ids_batch(task_ids)]


def _grpc_get_test_results_by_task_and_case(test_case_ids, task_ids=None):
    """通过 gRPC (task_service.TaskDataService) 按 test_case_id + task_id 批量查询 TestResult。

    由于 gRPC 接口按 task_id 查询，此处遍历 task_ids 拉取后按 test_case_id 过滤。
    返回 list[dict]，并剔除 excluded=true / deleted=true 的结果（INT-305）。
    """
    return _drop_removed_results([
        _dto_to_dict(d)
        for d in _task_data.get_test_results_by_task_and_case(test_case_ids, task_ids)
    ])


# ======================================================================
# EvaluationDataService —— 维度评估结果查询
# ======================================================================

def _grpc_get_dimension_results_by_result_ids(result_ids, include_body=False):
    """通过 gRPC (evaluation_service.EvaluationDataService) 批量查询维度评估结果。

    返回 {result_id: [item_dict, ...]} 映射，item_dict 含
    dimension_id / dimension_name / dimension_value / api_raw_response 等字段。

    Args:
        include_body: INT-1752 —— 是否携带 api_request_body / api_raw_response。
            加权聚合（weighted_sum_ratio / weighted_wer）与报告详情按需展开
            原始响应时为 True；默认 False 保持既有轻量载荷。
    """
    raw = _eval_data.get_dimension_results_by_result_ids(result_ids, include_body=include_body)
    return {rid: [_dto_to_dict(d) for d in items] for rid, items in raw.items()}


def _grpc_get_dimension_results_with_body(result_ids):
    """带原始响应批量查询维度结果，并返回覆盖信息（INT-2379 C2）。

    Returns:
        (dim_results_map, coverage):
            dim_results_map: {result_id: [item_dict, ...]}
            coverage: {requested, covered, missing, missing_total,
                       failed_chunks, dropped_ids, reason}
    """
    result = _eval_data.get_dimension_results_with_body(result_ids)
    dim_map = {rid: [_dto_to_dict(d) for d in items]
               for rid, items in (result.dim_map or {}).items()}
    return dim_map, result.coverage()


def _grpc_iter_dimension_results_with_body(result_ids):
    """逐块产出带原始响应的维度结果（INT-2381）。

    Yields:
        (chunk_map, chunk_coverage)
        chunk_map: {result_id: [item_dict, ...]} 单块结果，调用方提取标量后即可释放；
        chunk_coverage: {requested_ids, covered_ids, failed_chunks, dropped_ids}
    """
    for chunk_map, coverage in _eval_data.iter_dimension_results_with_body(result_ids):
        yield (
            {rid: [_dto_to_dict(d) for d in items]
             for rid, items in (chunk_map or {}).items()},
            coverage,
        )


# ======================================================================
# EvaluationConfigService —— 维度配置查询
# ======================================================================

def _grpc_list_dimensions_all():
    """通过 gRPC (evaluation_service.EvaluationConfigService) 查询所有启用的维度列表。

    返回 list[dict]，每个 dict 含 id / name / weight / score_unit /
    decimal_places / statistic_method 等字段。
    """
    return [_dto_to_dict(d) for d in _eval_cfg.list_dimensions_all()]


def _grpc_get_dimension_by_ids(dim_ids):
    """通过 gRPC (evaluation_service.EvaluationConfigService) 按 ID 批量查询维度。

    返回 {dim_id_str: dimension_dict} 映射。
    """
    raw = _eval_cfg.get_dimension_by_ids(dim_ids)
    return {k: _dto_to_dict(v) for k, v in raw.items()}


# ======================================================================
# AlgorithmConfigService —— 维度参数查询
# ======================================================================

def _grpc_get_dimension_params(dimension_id):
    """通过 gRPC (task_service.AlgorithmConfigService) 查询维度参数列表。

    返回 list[dict]，每个 dict 含 param_code / field_path / field_type /
    agg_role / output_role / visible_in_report / param_direction 等字段。
    """
    return [_dto_to_dict(d) for d in _algo.get_dimension_params(dimension_id)]


def _grpc_algo_normalize_algorithm_params(algorithm_params=None):
    """通过 gRPC (algorithm_service.AlgorithmQueryService) 规范化算法参数为 dict。"""
    return _dto_to_dict(_algo.normalize_algorithm_params(algorithm_params))


def _grpc_algo_get_reference_params_for_report(reference_params_col=None):
    """通过 gRPC (algorithm_service.AlgorithmQueryService) 获取报告用参考参数 dict。"""
    return _dto_to_dict(_algo.get_reference_params_for_report(reference_params_col))


def _grpc_algo_get_field_mapping(algorithm_type=None, api_id=None):
    """通过 gRPC (algorithm_service.AlgorithmQueryService) 获取算法字段映射快照。

    ``api_id`` 非空时按该 API 的「策略 + 实例覆盖」解析声明（算法类型级默认层已废弃）。
    """
    return _dto_to_dict(_algo.get_full_field_mapping(algorithm_type or '', api_id=api_id))


# ======================================================================
# TestCaseConfigService —— 测试用例查询
# ======================================================================

def _grpc_list_testcases_by_ids(test_case_ids):
    """通过 gRPC (task_service.TestCaseConfigService) 按 ID 批量查询测试用例。

    返回 {id: dict} 映射。TestCaseConfigService 没有按 ID 批量查询的 RPC，
    ACL 侧按 id 逐条调 GetTestCaseDetail（受限并发 + 超时容错，INT-1572），
    不再用 ListTestCases 大分页全表拉取后过滤。

    只需「是否取全」的调用方（报告统计，INT-1572 返工 P2）用
    ``_grpc_lookup_testcases_by_ids`` 取完整口径。
    """
    return _grpc_lookup_testcases_by_ids(test_case_ids)['items']


def _grpc_lookup_testcases_by_ids(test_case_ids):
    """同上，返回完整查询结果（INT-1572 返工）。

    Returns:
        dict：{items: {id: dict}, missing_ids: [id], incomplete_ids: [id], partial: bool}
        - missing_ids：请求了但没取到的 id（软删 / 不存在 / 查询未完成）
        - incomplete_ids：其中因整批截止 / 单条超时 / 失败而未完成查询的 id
        - partial：是否存在未完成查询（True 时调用方不得把结果当完整数据用）
    """
    raw = _testcase.list_testcases_by_ids(test_case_ids)
    return {
        'items': {k: _dto_to_dict(v) for k, v in raw.items.items()},
        'missing_ids': list(raw.missing_ids),
        'incomplete_ids': list(raw.incomplete_ids),
        'partial': raw.partial,
    }


# ======================================================================
# TagConfigService —— 标签分类查询
# ======================================================================

def _grpc_get_tag_category(category_id):
    """通过 gRPC (task_service.TagConfigService) 查询单个 TagCategory，返回 dict 或 None。"""
    return _dto_to_dict(_tag.get_tag_category(category_id))


def _grpc_get_tags_by_category():
    """通过 gRPC (task_service.TagConfigService) 查询按分类分组的标签全量。

    INT-2100 路线 A：返回 GetTagsByCategory 的 data 信封
    （{items: [{category, tags}, ...], total, ...}），供报告生成侧按名解析
    字符串 tag 的分类；查询失败返回 None（调用方按「无分类」兜底，不丢标签）。
    """
    return _dto_to_dict(_tag.get_tags_by_category())


# ======================================================================
# DeviceConfigService —— 设备查询
# ======================================================================

def _grpc_get_device(device_id):
    """通过 gRPC (device_service.DeviceConfigService) 查询单个 Device，返回 dict 或 None。"""
    return _dto_to_dict(_device.get_device(device_id))


def _grpc_get_devices_by_ids(device_ids):
    """通过 gRPC 批量查询 Device（device_service.DeviceConfigService），返回 {id: dict} 映射。"""
    raw = _device.get_devices_by_ids(device_ids)
    return {k: _dto_to_dict(v) for k, v in raw.items()}


# ======================================================================
# PlaybackConfigService —— 播放设备查询
# ======================================================================

def _grpc_get_playback_device(device_id):
    """通过 gRPC (device_service.PlaybackConfigService) 查询单个 PlaybackDevice，返回 dict 或 None。"""
    return _dto_to_dict(_playback.get_playback_device(device_id))


def _grpc_get_playback_devices_by_ids(device_ids):
    """通过 gRPC 批量查询 PlaybackDevice，返回 {id: dict} 映射。"""
    raw = _playback.get_playback_devices_by_ids(device_ids)
    return {k: _dto_to_dict(v) for k, v in raw.items()}


# ======================================================================
# AudioConfigService —— 音频查询
# ======================================================================

def _grpc_get_audio(audio_id):
    """通过 gRPC (audio_service.AudioConfigService) 查询单个 Audio，返回 dict 或 None。"""
    return _dto_to_dict(_audio.get_audio(audio_id))


def _grpc_get_audios_by_ids(audio_ids):
    """通过 gRPC 批量查询 Audio（audio_service.AudioConfigService），返回 {id: dict} 映射。"""
    raw = _audio.get_audios_by_ids(audio_ids)
    return {k: _dto_to_dict(v) for k, v in raw.items()}


# ======================================================================
# APITestService —— API 配置查询
# ======================================================================

def _grpc_get_api(api_id):
    """通过 gRPC (api_test_service.APITestService) 查询单个 API，返回 dict 或 None。"""
    return _dto_to_dict(_api.get_api(api_id))


def _grpc_get_apis_by_ids(api_ids):
    """通过 gRPC 批量查询 API（api_test_service.APITestService），返回 {id: dict} 映射。"""
    raw = _api.get_apis_by_ids(api_ids)
    return {k: _dto_to_dict(v) for k, v in raw.items()}


# ======================================================================
# TaskMergeRelation —— 任务合并关系查询
# ======================================================================

def _grpc_get_task_merge_relations(merged_task_id):
    """通过 gRPC 查询 TaskMergeRelation（按 merged_task_id，客户端过滤）。"""
    return [_dto_to_dict(d) for d in _merge.get_task_merge_relations(merged_task_id)]


def _grpc_get_task_merge_relations_by_source(source_task_id):
    """通过 gRPC 查询 TaskMergeRelation（按 source_task_id，客户端过滤）。"""
    return [_dto_to_dict(d) for d in _merge.get_task_merge_relations_by_source(source_task_id)]


# ======================================================================
# 维度对象 dict/ORM 兼容访问器（纯属性读取，无 gRPC 调用）
# ======================================================================

def _dim_id(dim):
    """从维度对象（dict 或 ORM）读取 id。"""
    if isinstance(dim, dict):
        return dim.get('id')
    return getattr(dim, 'id', None)


def _dim_name(dim):
    """从维度对象（dict 或 ORM）读取 name。"""
    if isinstance(dim, dict):
        return dim.get('name')
    return getattr(dim, 'name', None)


def _dim_type_and_parent(dim):
    """从维度对象（dict 或 ORM/DTO）读取 (dimension_type, parent_dimension_id)。"""
    if isinstance(dim, dict):
        return dim.get('dimension_type') or 'main', dim.get('parent_dimension_id')
    return getattr(dim, 'dimension_type', None) or 'main', getattr(dim, 'parent_dimension_id', None)


def _dim_weight(dim):
    """从维度对象读取 weight。"""
    if isinstance(dim, dict):
        return dim.get('weight')
    return getattr(dim, 'weight', None)


def _dim_statistic_method(dim):
    """从维度对象读取 statistic_method。"""
    if isinstance(dim, dict):
        return dim.get('statistic_method')
    return getattr(dim, 'statistic_method', None)


def _dim_agg_denominator(dim):
    """从维度对象读取 agg_denominator（比率/达标率分母口径，默认 'case'）。"""
    if isinstance(dim, dict):
        return dim.get('agg_denominator') or 'case'
    return getattr(dim, 'agg_denominator', None) or 'case'


def _dim_exclude_rounds(dim):
    """从维度对象读取 exclude_rounds（按轮次统计时排除的轮次，默认空集）。"""
    if isinstance(dim, dict):
        return set(dim.get('exclude_rounds') or [])
    return set(getattr(dim, 'exclude_rounds', None) or [])


def _dim_sort_order(dim):
    """从维度对象读取 sort_order（报告页展示顺序，默认 0）。"""
    if isinstance(dim, dict):
        return dim.get('sort_order') or 0
    return getattr(dim, 'sort_order', None) or 0


def _dim_score_unit(dim):
    """从维度对象读取 score_unit。"""
    if isinstance(dim, dict):
        return dim.get('score_unit')
    return getattr(dim, 'score_unit', None)


def _dim_decimal_places(dim):
    """从维度对象读取 decimal_places。"""
    if isinstance(dim, dict):
        return dim.get('decimal_places')
    return getattr(dim, 'decimal_places', None)


def _dim_result_dim_id(dr):
    """从维度结果对象读取 dimension_id。"""
    if isinstance(dr, dict):
        return dr.get('dimension_id') or dr.get('id')
    return getattr(dr, 'dimension_id', None) or getattr(dr, 'id', None)


def _dim_result_value(dr):
    """从维度结果对象读取 dimension_value。"""
    if isinstance(dr, dict):
        return dr.get('dimension_value') or dr.get('value')
    return getattr(dr, 'dimension_value', None)


def _dim_result_raw_response(dr):
    """从维度结果对象读取 api_raw_response。"""
    if isinstance(dr, dict):
        return dr.get('api_raw_response')
    return getattr(dr, 'api_raw_response', None)
