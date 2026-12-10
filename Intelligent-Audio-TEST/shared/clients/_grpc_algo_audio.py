# -*- coding: utf-8 -*-
"""algorithm_service / audio_service gRPC 便捷封装（从 grpc_clients.py 拆分，P4-4）。

封装 algorithm_service.AlgorithmQueryService / AlgorithmDefinitionService 与
audio_service 的通用 RPC 调用，替代原 shared/algorithm 包。
"""
from shared.clients._grpc_stubs import (
    get_algorithm_config_service_stub,
    get_algorithm_definition_service_stub,
    get_audio_config_service_stub,
    get_audio_service_stub,
)


def call_algo_config_rpc(method_name: str, **kwargs):
    """通用调用 task_service.AlgorithmConfigService RPC，返回解析后的 data（dict/list）

    Args:
        method_name: RPC 方法名（如 'ListAlgorithms'）
        **kwargs: 请求字段

    Returns:
        解析后的 data 字段（dict 或 list），失败返回 None
    """
    from shared.utils.log_handler import log_not_emit
    try:
        from shared.proto import task_service_pb2 as task_pb
        from shared.utils.grpc_json import loads as _loads
        stub = get_algorithm_config_service_stub()
        req_cls = getattr(task_pb, f'{method_name}Request')
        req = req_cls(**kwargs)
        resp = getattr(stub, method_name)(req)
        if not resp.success:
            log_not_emit('WARNING', 'grpc_clients',
                         f'gRPC {method_name} failed: {resp.message}', category='algorithm')
            return None
        return _loads(resp.data, {})
    except Exception as e:
        log_not_emit('ERROR', 'grpc_clients',
                     f'gRPC {method_name} exception: {e}', category='algorithm')
        return None


def list_reference_params(algorithm_type: str):
    """通过 gRPC 获取参考参数列表（algorithm_service.ListReferenceParams）

    Returns:
        参考参数 dict 列表，失败返回空列表
    """
    from shared.utils.log_handler import log_not_emit
    try:
        from shared.proto import algorithm_service_pb2 as _algo_pb
        from shared.utils.grpc_json import loads as _loads
        stub = get_algorithm_definition_service_stub()
        req = _algo_pb.ListReferenceParamsRequest(algorithm_type=algorithm_type or '')
        resp = stub.ListReferenceParams(req)
        if resp.success:
            return (_loads(resp.data, {}) or {}).get('parameters', []) or []
    except Exception as e:
        log_not_emit('ERROR', 'grpc_clients',
                     f'list_reference_params failed: {e}', category='algorithm')
    return []


def get_audios_by_ids(audio_ids):
    """通过 gRPC 批量获取音频数据（audio_service.GetAudiosByIds）

    对端契约：data 为 JSON 数组（[audio_dict, ...]，无 items 包装），
    兼容历史 {"items": [...]} 包装。

    Returns:
        {audio_id: {...}, ...} 或空 dict
    """
    from shared.utils.log_handler import log_not_emit
    if not audio_ids:
        return {}
    try:
        from shared.proto import audio_service_pb2 as e2e_pb
        from shared.utils.grpc_json import loads as _loads
        stub = get_audio_config_service_stub()
        import json as _json
        req = e2e_pb.GetAudiosByIdsRequest(data=_json.dumps({"ids": list(audio_ids)}))
        resp = stub.GetAudiosByIds(req)
        if not resp.success:
            log_not_emit('WARNING', 'grpc_clients',
                         f'get_audios_by_ids failed: {resp.message}', category='algorithm')
            return {}
        data = _loads(resp.data, {})
        items = data.get('items', []) if isinstance(data, dict) else data if isinstance(data, list) else []
        audio_map = {}
        for item in items:
            if isinstance(item, dict) and item.get('id') is not None:
                audio_map[item['id']] = item
        if not audio_map:
            log_not_emit('WARNING', 'grpc_clients',
                         f'get_audios_by_ids returned 0/{len(audio_ids)} audios (ids={list(audio_ids)})',
                         category='algorithm')
        return audio_map
    except Exception as e:
        log_not_emit('ERROR', 'grpc_clients',
                     f'get_audios_by_ids failed: {e}', category='algorithm')
        return {}


def get_audio_by_id(audio_id):
    """通过 gRPC 获取单个音频（audio_service.GetAudio）

    Returns:
        音频 dict 或 None
    """
    from shared.utils.log_handler import log_not_emit
    if not audio_id:
        return None
    try:
        from shared.proto import audio_service_pb2 as e2e_pb
        from shared.utils.grpc_json import loads as _loads
        stub = get_audio_config_service_stub()
        resp = stub.GetAudio(e2e_pb.GetAudioRequest(audio_id=int(audio_id)))
        if not resp.success:
            return None
        return _loads(resp.data, {}) or {}
    except Exception as e:
        log_not_emit('ERROR', 'grpc_clients',
                     f'get_audio_by_id failed: {e}', category='algorithm')
        return None


def audio_prepare_audios(audio_ids, playback_device_ids):
    """通过 gRPC 预下载并按设备目标采样率重采样音频（audio_service.PrepareAudios）

    Args:
        audio_ids: 音频 ID 列表 [int, ...]
        playback_device_ids: 播放设备 ID 列表 [int|str, ...]

    Returns:
        嵌套映射 {audio_id: {target_rate: local_path, "original": local_path}} 或空 dict
    """
    from shared.utils.log_handler import log_not_emit
    if not audio_ids:
        return {}
    try:
        from shared.proto import audio_service_pb2 as e2e_pb
        from shared.utils.grpc_json import loads as _loads, dumps as _dumps
        stub = get_audio_service_stub()
        req = e2e_pb.PrepareAudiosRequest(
            data=_dumps({
                'audio_ids': list(audio_ids),
                'playback_device_ids': list(playback_device_ids or []),
            }),
        )
        resp = stub.PrepareAudios(req)
        if not resp.success:
            log_not_emit('WARNING', 'grpc_clients',
                         f'PrepareAudios failed: {resp.message}', category='algorithm')
            return {}
        return _loads(resp.data, {}) or {}
    except Exception as e:
        log_not_emit('ERROR', 'grpc_clients',
                     f'audio_prepare_audios failed: {e}', category='algorithm')
        return {}


# ==================== algorithm query 便捷封装（迁移自 shared/algorithm）====================

def _call_algo_query_rpc(method_name: str, **kwargs):
    """通用调用 algorithm_service.AlgorithmQueryService RPC，返回解析后的 data

    超时/连接异常重试一次（含参考快照读取）：单次 gRPC 超时会把参考参数
    静默读成空，导致下游评估按空参考打分，这里避免一次性超时直接退化。

    Args:
        method_name: RPC 方法名
        **kwargs: 请求字段

    Returns:
        解析后的 data 字段（dict/list），失败返回 None
    """
    import time as _time
    from shared.utils.log_handler import log_not_emit
    last_error = None
    for attempt in range(2):
        try:
            from shared.utils.grpc_json import loads as _loads
            from shared.clients._grpc_stubs import get_algorithm_query_service_stub
            stub = get_algorithm_query_service_stub()
            from shared.proto import algorithm_service_pb2 as _algo_pb2
            req_cls = getattr(_algo_pb2, f'{method_name}Request')
            req = req_cls(**kwargs)
            resp = getattr(stub, method_name)(req)
            if not resp.success:
                log_not_emit('WARNING', 'grpc_clients',
                             f'AlgorithmQuery {method_name} failed: {resp.message}', category='algorithm')
                return None
            return _loads(resp.data, {})
        except Exception as e:
            last_error = e
            if attempt == 0:
                _time.sleep(0.5)
    log_not_emit('ERROR', 'grpc_clients',
                 f'AlgorithmQuery {method_name} exception: {last_error}', category='algorithm')
    return None


def _with_scope(kwargs: dict, api_id=None, device_id=None) -> dict:
    """INT-1757（C6b）/ 设备级作用域：作用域值非空才写入请求。

    proto3 ``optional int32`` 用 presence 区分「未传」（回落算法级默认）
    与显式传值；未传时不写该键，避免把 None 当作用域值下发。
    """
    for key, value in (('api_id', api_id), ('device_id', device_id)):
        if value is None:
            continue
        try:
            kwargs[key] = int(value)
        except (TypeError, ValueError):
            pass
    return kwargs


def algo_get_algorithm_config(algorithm_type: str):
    """获取算法定义配置（含 device/api/case params + mappings）"""
    return _call_algo_query_rpc('GetAlgorithmConfig', algorithm_type=algorithm_type or '')


def algo_get_all_algorithms():
    """获取所有在线算法列表"""
    return _call_algo_query_rpc('GetAllAlgorithmsList') or []


def algo_get_device_params(algorithm_type: str, device_id=None):
    """获取设备参数列表（device_id 传入时按设备级合并覆盖算法级）"""
    return _call_algo_query_rpc('GetDeviceParamsList', **_with_scope(
        {'algorithm_type': algorithm_type or ''}, device_id=device_id)) or []


def algo_get_api_params(algorithm_type: str, api_id=None):
    """获取 API 参数列表（api_id 传入时按 API 实例级合并覆盖算法级）"""
    return _call_algo_query_rpc('GetApiParamsList', **_with_scope(
        {'algorithm_type': algorithm_type or ''}, api_id)) or []


def algo_get_case_params(algorithm_type: str):
    """获取用例参数列表"""
    return _call_algo_query_rpc('GetCaseParamsList', algorithm_type=algorithm_type or '') or []


def algo_get_reference_params_list(algorithm_type: str):
    """获取参考参数列表"""
    return _call_algo_query_rpc('GetReferenceParamsList', algorithm_type=algorithm_type or '') or []


def algo_get_param_mapping(
    algorithm_type: str, component_type: str, api_id=None, device_id=None
):
    """获取参数映射（api_id / device_id 传入时按实例级合并覆盖算法级）"""
    return _call_algo_query_rpc('GetParamMappingForComponent', **_with_scope(
        {'algorithm_type': algorithm_type or '',
         'component_type': component_type or ''}, api_id, device_id)) or []


def algo_get_evaluation_dimension_params(dimension_id: int):
    """获取评估维度参数"""
    return _call_algo_query_rpc('GetEvaluationDimensionParams', dimension_id=int(dimension_id)) or []


def algo_get_algorithm_definition(algorithm_type: str):
    """获取算法定义信息"""
    return _call_algo_query_rpc('GetAlgorithmDefinitionInfo', algorithm_type=algorithm_type or '')


def algo_reload_config():
    """重新加载算法配置缓存"""
    return _call_algo_query_rpc('ReloadConfig')


def algo_get_field_mappings(algorithm_type: str, api_id=None, device_id=None):
    """获取字段定义（original + mapped），返回 FieldMapperWrapper

    api_id / device_id 传入时按实例级合并覆盖算法级（INT-1757 / 设备级作用域）。
    """
    from shared.utils.field_mapper_wrapper import FieldMapperWrapper
    data = _call_algo_query_rpc('GetFieldMappings', **_with_scope(
        {'algorithm_type': algorithm_type or ''}, api_id, device_id)) or {}
    return FieldMapperWrapper(data)


def algo_get_evaluation_field_mappings(algorithm_type: str):
    """获取评估字段映射"""
    return _call_algo_query_rpc('GetEvaluationFieldMappings', algorithm_type=algorithm_type or '') or {}


def algo_build_api_request_data(algorithm_type: str, device_params=None, api_params=None,
                                case_config=None, api_id=None, **kwargs):
    """构建 API 请求参数（api_id 非空时输入声明按该 API 的策略 + 覆盖解析）"""
    import json as _json
    data = _json.dumps({
        'device_params': device_params or {},
        'api_params': api_params or {},
        'case_config': case_config or {},
        'kwargs': kwargs,
    }, ensure_ascii=False)
    return _call_algo_query_rpc(
        'BuildApiRequestData',
        **_with_scope({'algorithm_type': algorithm_type or '', 'data': data}, api_id),
    ) or {}


def algo_convert_field_value(transform_type: str, value):
    """转换字段值"""
    import json as _json
    return _call_algo_query_rpc('ConvertFieldValue',
                               transform_type=transform_type or 'none',
                               data=_json.dumps({'value': value}, ensure_ascii=False))


def algo_convert_field_values(items):
    """批量转换字段值（INT-1749，一次 RPC 处理 N 个值）。

    Args:
        items: ``[{'transform_type': str, 'value': Any}, ...]``

    Returns:
        与 items 同序的转换结果列表；服务端不可达 / 异常返回 None
        （调用方按原值落库，不因变换失败丢数据）。
    """
    import json as _json
    data = _call_algo_query_rpc(
        'ConvertFieldValues',
        data=_json.dumps({'items': list(items or [])}, ensure_ascii=False))
    if not isinstance(data, dict):
        return None
    return data.get('values')


def algo_get_output_fields(algorithm_type: str, device_type: str = None, api_id=None):
    """获取结果输出字段（api_id 传入时取该 API 实例的输出声明，INT-1757 / C6b）"""
    return _call_algo_query_rpc('GetOutputFields', **_with_scope(
        {'algorithm_type': algorithm_type or '',
         'device_type': device_type or ''}, api_id)) or []


def algo_get_device_output_fields(algorithm_type: str, device_id=None):
    """获取设备输出声明（algorithm_device_params(direction=output)，ACL 字段形态）。

    设备声明不进入 GetOutputFields 的展示字段清单（C0 裁定 3：API 声明优先且唯一），
    只供结果构建侧解析 rounds 轮内子键的参数类型与展示名（INT-1748）。
    复用既有 GetDeviceParamsList RPC（`algo_get_device_params`），不新增 RPC。
    """
    fields = []
    for p in algo_get_device_params(algorithm_type, device_id) or []:
        if not isinstance(p, dict) or p.get('direction') != 'output':
            continue
        code = p.get('code') or p.get('param_code')
        if not code:
            continue
        fields.append({
            'source': 'device',
            'source_param': code,
            'target_param': code,
            'param_type': p.get('type') or p.get('param_type') or 'text',
            # 只取显式展示名；为空时由策略回落为 param_code（与改造前的轮内 label 一致）
            'label': p.get('label'),
            'ui_order': p.get('ui_order') or 0,
        })
    return fields


def algo_get_reference_output_fields(algorithm_type: str):
    """获取参考输出字段"""
    return _call_algo_query_rpc('GetReferenceOutputFields', algorithm_type=algorithm_type or '') or []


def algo_extract_result_fields(algorithm_type: str, algorithm_result=None, result_data=None,
                               api_id=None):
    """从算法结果中提取字段（api_id 非空时输出声明按该 API 的策略 + 覆盖解析）"""
    import json as _json
    return _call_algo_query_rpc(
        'ExtractResultFields',
        **_with_scope({
            'algorithm_type': algorithm_type or '',
            'algorithm_result': _json.dumps(algorithm_result or {}, ensure_ascii=False),
            'result_data': _json.dumps(result_data or {}, ensure_ascii=False),
        }, api_id),
    ) or {}


def algo_get_timeline_fields(algorithm_type: str, api_id=None):
    """获取时间线字段（api_id 非空时输出声明按该 API 的策略 + 覆盖解析）"""
    return _call_algo_query_rpc(
        'GetTimelineFields',
        **_with_scope({'algorithm_type': algorithm_type or ''}, api_id),
    ) or []


def algo_get_full_field_mapping(algorithm_type: str, api_id=None):
    """获取完整字段映射（api_id 非空时按该 API 的策略 + 覆盖解析）。"""
    return _call_algo_query_rpc(
        'GetFullFieldMapping',
        **_with_scope({'algorithm_type': algorithm_type or ''}, api_id),
    ) or {}


def algo_extract_round_results(algorithm_result=None, device_type: str = None):
    """提取轮次结果"""
    import json as _json
    return _call_algo_query_rpc('ExtractRoundResults',
                               algorithm_result=_json.dumps(algorithm_result or {}, ensure_ascii=False),
                               device_type=device_type or '') or []


def algo_extract_case_all_params(case_config=None):
    """提取用例全部参数"""
    import json as _json
    return _call_algo_query_rpc('ExtractCaseAllParams',
                               case_config=_json.dumps(case_config or {}, ensure_ascii=False)) or {}


def algo_normalize_algorithm_params(algorithm_params=None):
    """规范化算法参数为 dict"""
    import json as _json
    return _call_algo_query_rpc('NormalizeAlgorithmParams',
                               algorithm_params=_json.dumps(algorithm_params or {}, ensure_ascii=False)) or {}


def algo_normalize_algorithm_params_to_list(algorithm_params=None):
    """规范化算法参数为 list"""
    import json as _json
    return _call_algo_query_rpc('NormalizeAlgorithmParamsToList',
                               algorithm_params=_json.dumps(algorithm_params or [], ensure_ascii=False)) or []


def algo_get_round_algo_params(algorithm_params_col=None, round_number: int = 0):
    """获取指定轮次算法参数"""
    import json as _json
    return _call_algo_query_rpc('GetRoundAlgoParams',
                               algorithm_params_col=_json.dumps(algorithm_params_col or [], ensure_ascii=False),
                               round_number=int(round_number)) or {}


def algo_get_algo_param(algorithm_params=None, field_code: str = ''):
    """从参数列表获取指定字段值"""
    import json as _json
    result = _call_algo_query_rpc('GetAlgoParam',
                                  algorithm_params=_json.dumps(algorithm_params or [], ensure_ascii=False),
                                  field_code=field_code)
    return result.get('value') if result else None


def algo_build_case_form_schema(algorithm_type: str):
    """构建用例表单 schema"""
    return _call_algo_query_rpc('BuildCaseFormSchema', algorithm_type=algorithm_type or '') or {}


def algo_generate_reference_params(test_case_config=None, round_data=None):
    """生成参考参数"""
    import json as _json
    data = _json.dumps({
        'test_case_config': test_case_config or {},
        'round_data': round_data or {},
    }, ensure_ascii=False)
    return _call_algo_query_rpc('GenerateReferenceParams', data=data) or []


def algo_load_reference_params_file(filepath: str = ''):
    """从 OSS 加载参考参数"""
    return _call_algo_query_rpc('LoadReferenceParamsFile', filepath=filepath or '') or []


def algo_get_reference_text(reference_params_col=None, code: str = ''):
    """获取参考文本"""
    import json as _json
    result = _call_algo_query_rpc('GetReferenceTextValue',
                                  reference_params_col=_json.dumps(reference_params_col or [], ensure_ascii=False),
                                  code=code or '')
    return result.get('text', '') if result else ''


def algo_get_all_reference_params(reference_params_col=None):
    """获取所有参考参数"""
    import json as _json
    return _call_algo_query_rpc('GetAllReferenceParams',
                               reference_params_col=_json.dumps(reference_params_col or [], ensure_ascii=False)) or []


def algo_get_reference_params_for_report(reference_params_col=None):
    """获取报告用参考参数

    失败返回 None（不再静默吞成 {}），由报告侧 ACL 负责重试并抛出明确错误，
    避免参考参数缺失时报告继续以空参数生成。
    """
    import json as _json
    return _call_algo_query_rpc('GetReferenceParamsForReport',
                               reference_params_col=_json.dumps(reference_params_col or [], ensure_ascii=False))
