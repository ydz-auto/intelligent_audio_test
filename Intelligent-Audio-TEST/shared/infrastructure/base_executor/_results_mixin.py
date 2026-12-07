# -*- coding: utf-8 -*-
"""测试结果处理与评估提交"""
import json
import copy

from shared.models.common_enums import DeviceType


class EvaluationSubmitError(Exception):
    """评估提交失败（EvaluateCase gRPC 调用异常）

    INT-169：与执行失败区分口径——评估提交失败不改变执行终态，由各
    executor 捕获后按「执行结果保持 + evaluation_status=FAILED 终态」收口
    （对齐 INT-123 API 链 _finalize_evaluation_submit_failure 约定）。
    """


class ResultsMixin:
    """执行器基类结果处理与评估方法"""

    @staticmethod
    def _is_reference_param_grouping(value):
        """判断 dict 是否为 {result_type: [params]} 分组形态。

        参考参数取值本身可能是列表（如 segments），仅当所有值均为列表且其中
        元素是带 code 的参数对象时才判为按结果类型分组，避免误判 code→value。
        """
        if not isinstance(value, dict) or not value:
            return False
        values = [v for v in value.values() if v is not None]
        if not values or not all(isinstance(v, list) for v in values):
            return False
        for items in values:
            for item in items:
                if isinstance(item, dict) and 'code' in item:
                    return True
                if hasattr(item, 'code'):
                    return True
        return False

    @staticmethod
    def _normalize_reference_params(reference_params):
        """参考参数统一为 {code: value}。

        兼容：params 列表（含 DTO）、按 result_type 分组的 dict（取首个非空组）、
        已是 code→value 的 dict。返回空 dict 表示无可用参考。
        """
        from shared.utils.dto_utils import dto_to_dict

        if not reference_params:
            return {}
        if isinstance(reference_params, list):
            out = {}
            for item in reference_params:
                if hasattr(item, 'code'):
                    code, val = item.code, getattr(item, 'value', None)
                elif isinstance(item, dict):
                    code, val = item.get('code'), item.get('value')
                else:
                    continue
                if code:
                    out[code] = val
            return out
        if not isinstance(reference_params, dict) and hasattr(reference_params, '__dict__'):
            reference_params = dto_to_dict(reference_params)
        if isinstance(reference_params, dict):
            if ResultsMixin._is_reference_param_grouping(reference_params):
                for group in reference_params.values():
                    if group:
                        return ResultsMixin._normalize_reference_params(group)
                return {}
            return dict(reference_params)
        return {}

    @staticmethod
    def _reference_params_to_list(reference_params):
        """参考参数统一为评估侧期望的列表形态 [{code, value}]。

        evaluation_service 的 round_data_builder 按 code 遍历列表取对齐参考，
        因此下传 adjusted_reference_params 必须是列表：按 result_type 分组时
        优先取整体评估常用组（final/recording/...），code→value 时还原为列表。
        """
        from shared.utils.dto_utils import dto_to_dict

        if not reference_params:
            return []
        if isinstance(reference_params, list):
            return [item for item in reference_params if isinstance(item, dict)]
        if not isinstance(reference_params, dict) and hasattr(reference_params, '__dict__'):
            reference_params = dto_to_dict(reference_params)
        if isinstance(reference_params, dict):
            if ResultsMixin._is_reference_param_grouping(reference_params):
                for key in ('final', 'recording', 'realtime', 'voice', 'asr', 'api', 'e2e'):
                    group = reference_params.get(key)
                    if group:
                        return ResultsMixin._reference_params_to_list(group)
                for group in reference_params.values():
                    if group:
                        return ResultsMixin._reference_params_to_list(group)
                return []
            return [{'code': k, 'value': v} for k, v in reference_params.items()]
        return []

    def _evaluate_result(self, task_id, result_id, test_case_id, algo_result,
                         case_config, case_reference_params, algorithm_type,
                         device_type=DeviceType.PHYSICAL.value, case_algorithm_params=None,
                         reference_params_col=None, round_number=None,
                         algorithm_params_col=None, adjusted_reference_params=None, **kwargs):
        """评估测试结果（通过 gRPC 调用 evaluation_service.EvaluateCase）

        adjusted_reference_params：执行期做时间轴对齐后得到的参考参数（可能按
        result_type 分组）。有值时优先用于评估，让对齐结果真正进入首评链路，
        而非只落库等重评/报告时才被读到。

        依赖通过抽象方法注入：
        - _get_algorithm_acl(): 返回 algorithm_service ACL 仓储
        - _get_task_data_acl(): 返回 task_service ACL 仓储（含 submit_evaluate_case 代理）
        """
        from shared.utils.dto_utils import dto_to_dict
        from shared.utils.grpc_json import dumps as _dumps

        # 对齐后的参考：列表形态下传评估（round_data_builder 按 code 遍历），
        # 字典形态用于本方法内抽取参考字段，二者取自同一组，保证口径一致
        adjusted_reference_params_list = self._reference_params_to_list(adjusted_reference_params)
        adjusted_reference_params = self._normalize_reference_params(adjusted_reference_params_list)
        case_reference_params = self._normalize_reference_params(case_reference_params)
        # 对齐后的参考优先：评估侧 case_loader 也认 adjusted_reference_params，双写保证一致
        effective_reference_params = adjusted_reference_params or case_reference_params

        if isinstance(algo_result, str):
            try:
                algo_result = json.loads(algo_result)
            except (json.JSONDecodeError, TypeError):
                algo_result = {}

        full_case_params = {
            'algorithm_type': algorithm_type,
            'algorithm_params': case_algorithm_params or {},
            'reference_params': effective_reference_params or {},
            'reference_params_col': reference_params_col,
        }

        algo_acl = self._get_algorithm_acl()
        eval_params = algo_acl.extract_case_all_params(full_case_params)
        if hasattr(eval_params, '__dict__'):
            eval_params = dto_to_dict(eval_params)
        eval_params = (eval_params.get('evaluation', {}) or {}) if isinstance(eval_params, dict) else {}

        eval_params['algorithm_type'] = algorithm_type
        eval_params['device_type'] = device_type
        if adjusted_reference_params_list:
            eval_params['adjusted_reference_params'] = adjusted_reference_params_list
        if round_number is not None:
            eval_params['round_number'] = round_number
        if reference_params_col is not None:
            eval_params['reference_params_col'] = reference_params_col
        # 按轮分组的 algorithm_params 列（[{round_number, params}]）原样透传，
        # 供评估侧 _build_rounds_list 的 source='case' 映射按轮取 is_reject/timing/type。
        # 不传则 rounds 缺逐轮 is_reject（空串被拒识裁判当 false），整例跳过、报告无评估明细。
        if isinstance(algorithm_params_col, list) and any(
            isinstance(item, dict) and 'round_number' in item for item in algorithm_params_col
        ):
            eval_params['algorithm_params_col'] = algorithm_params_col
        elif isinstance(case_algorithm_params, list) and any(
            isinstance(item, dict) and 'round_number' in item for item in case_algorithm_params
        ):
            eval_params['algorithm_params_col'] = case_algorithm_params

        self._log(
            level='DEBUG',
            content=f"[_evaluate_result] 调用评估服务(通过ACL) task_id={task_id}, result_id={result_id}, eval_params={json.dumps(eval_params, ensure_ascii=False, indent=2)[:500]}",
            task_id=task_id,
            test_case_id=test_case_id
        )

        # 通过 ACL 仓储调用 evaluation_service 的 EvaluateCase
        # INT-169: 提交失败以专用异常上抛，executor 侧区分评估失败/执行失败口径
        try:
            self._get_task_data_acl().submit_evaluate_case(
                task_id=task_id,
                result_id=result_id,
                test_case_id=test_case_id,
                algorithm_result=algo_result,
                **eval_params,
            )
        except Exception as e:
            raise EvaluationSubmitError(str(e)) from e

        self._log(
            level='INFO',
            content=f"评估已提交: task_id={task_id}, result_id={result_id}",
            task_id=task_id,
            test_case_id=test_case_id
        )

    def _process_results_base(self, task_id, test_case_id, all_results, case_config,
                              case_reference_params, algorithm_type,
                              device_id_field='device_id', api_id_field='api_id'):
        """处理测试结果基类方法"""
        from shared.utils.dto_utils import dto_to_dict

        if isinstance(case_reference_params, list):
            ref_params_dict = {}
            for item in case_reference_params:
                code = item.code if hasattr(item, 'code') else item.get('code')
                val = item.value if hasattr(item, 'value') else item.get('value')
                if code:
                    ref_params_dict[code] = val
            case_reference_params = ref_params_dict
        elif case_reference_params and hasattr(case_reference_params, '__dict__'):
            case_reference_params = dto_to_dict(case_reference_params)

        if not all_results:
            return {'execution_success': False, 'all_eval_items': [], 'case_params': {}}

        mapper = self._get_result_mapper()
        converted = mapper.convert_results(all_results, algorithm_type)

        algo_acl = self._get_algorithm_acl()

        all_eval_items = []
        execution_success = True
        case_params = case_config.copy() if isinstance(case_config, dict) else {}

        for result_item in converted:
            res = result_item.get('raw_results', result_item) if isinstance(result_item, dict) else {}
            if not isinstance(res, dict):
                res = {}

            success = res.get('success', True)

            # 按结果所属设备取作用域（未带则为算法级默认）
            device_id = (result_item.get('device_id') if isinstance(result_item, dict) else None) \
                or res.get('device_id')
            output_keys = _get_algorithm_output_keys(algorithm_type, algo_acl, device_id)
            mapped_output_keys = _get_mapped_device_output_field_keys(
                algorithm_type, algo_acl, device_id)
            ref_fields = _build_ref_fields({
                'case_reference_params': case_reference_params,
                'output_keys': output_keys,
                'mapped_output_keys': mapped_output_keys,
            })

            log_content = mapper.build_case_result_log(
                algorithm_type, res, ref_fields,
                task_id=task_id, test_case_id=test_case_id
            )

            self._log(
                level='INFO' if success else 'WARNING',
                content=log_content,
                task_id=task_id,
                test_case_id=test_case_id,
                device_id=res.get('device_id'),
                api_id=res.get('api_id')
            )

            if not success:
                execution_success = False

            all_eval_items.append({
                'res': res,
                'test_case_id': test_case_id,
                'result_id': result_item.get('result_id') if isinstance(result_item, dict) else None,
            })

        return {
            'execution_success': execution_success,
            'all_eval_items': all_eval_items,
            'case_params': case_params,
        }

    def _log_case_result(self, task_id, case_name, res, ref_fields, algorithm_type, test_case_id=None):
        """记录用例结果日志"""
        mapper = self._get_result_mapper()
        log_content = mapper.build_case_result_log(
            algorithm_type, res, ref_fields,
            task_id=task_id, test_case_id=test_case_id
        )
        self._log(
            level='INFO',
            content=log_content,
            task_id=task_id,
            test_case_id=test_case_id,
            device_id=res.get('device_id'),
            api_id=res.get('api_id')
        )


def _get_algorithm_output_keys(algorithm_type, algo_acl=None, device_id=None):
    """从算法配置派生 output_keys

    只看设备参数：API 参数已下沉到 API 实例作用域（每个 API 各自的策略 + 覆盖），
    本方法拿不到 api_id，且这些键（direction / source_lang / target_lang 的 code）
    历史上只来自设备参数。

    Args:
        algorithm_type: 算法类型
        algo_acl: algorithm_service ACL 仓储（由调用方注入）
        device_id: 设备级作用域（按该设备参数覆盖取键名）
    """
    output_keys = {}
    if algo_acl is None:
        from shared.clients.grpc_clients import algo_get_device_params as _get_dev
        params = _get_dev(algorithm_type, device_id=device_id) or []
    else:
        params = algo_acl.get_device_params(algorithm_type, device_id=device_id) or []
    for param in params:
        code = param.get('code', '')
        if 'direction' in code.lower():
            output_keys['direction'] = code
        elif 'source' in code.lower() and 'lang' in code.lower():
            output_keys['source_lang'] = code
        elif 'target' in code.lower() and 'lang' in code.lower():
            output_keys['target_lang'] = code
    return output_keys


def _get_mapped_device_output_field_keys(algorithm_type, algo_acl=None, device_id=None):
    """获取设备输出字段键列表（映射后，按设备级作用域）"""
    if algo_acl is None:
        from shared.clients.grpc_clients import algo_get_field_mappings
        field_defs = algo_get_field_mappings(algorithm_type, device_id=device_id)
    else:
        field_defs = algo_acl.get_field_mappings(algorithm_type, device_id=device_id)
    if not field_defs:
        return []
    return field_defs.get_mapped_device_output_field_keys(algorithm_type)


def _build_ref_fields(extra_params):
    """从 extra_params 提取 ref_fields"""
    def extract_value(val):
        if isinstance(val, dict) and 'value' in val:
            return val.get('value', '')
        return val

    ref_fields = {}
    for field_key, field_value in extra_params.items():
        if field_value:
            ref_fields[field_key] = extract_value(field_value)
    return ref_fields
