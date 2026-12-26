"""E2E 结果聚合：algorithm_result 构建、评估分数回填、DB 更新、TaskCase 状态

领域计算委托给 domain/services/E2ECalculationService，
gRPC 读写委托给 infrastructure/acl/TaskDataAclRepositoryImpl。
"""
import json
import logging

from shared.utils.grpc_json import loads as _loads, dumps as _dumps
from shared.utils.json_utils import deserialize_algorithm_result
from shared.utils.status_utils import derive_task_case_status
from shared.utils.status_constants import ExecutionStatus, EvaluationStatus
from shared.utils.query_utils import now_cst
from shared.utils.number_utils import to_finite_float
from shared.models.common_enums import DeviceType
from e2e_test_service.domain.services import E2ECalculationService
from e2e_test_service.infrastructure.acl import TaskDataAclRepositoryImpl

logger = logging.getLogger(__name__)


class E2EAggregator:
    """E2E 结果聚合器"""

    def __init__(self, executor):
        self._executor = executor
        self._task_data_repo = TaskDataAclRepositoryImpl()

    @property
    def _log(self):
        return self._executor._log

    def build_algorithm_result(self, task_id, all_round_results, case_config, algorithm_type):
        """从多轮原始结果构建 algo_result 结构（rounds[] + aggregated）"""
        return E2ECalculationService.build_algorithm_result(
            all_round_results, case_config, algorithm_type
        )

    def update_algorithm_result_evaluation(self, task_id, result_id):
        """从 DB 查各轮评估分数，回填到 rounds[].evaluation，并计算 aggregated 汇总值

        此方法在所有轮次评估完成后调用，聚合各维度分数到 algo_result。
        """
        try:
            test_result = self._task_data_repo.get_test_result_by_id(int(result_id))
            if not test_result:
                self._log(
                    level='ERROR',
                    content=f"[aggregate] TestResult 不存在: result_id={result_id}",
                    task_id=task_id
                )
                return

            algo_result = test_result.algorithm_result
            algo_result = deserialize_algorithm_result(algo_result)

            # DEBUG: 检查 record_file 是否存在
            _rounds_debug = algo_result.get('rounds', []) if isinstance(algo_result, dict) else []
            _output_keys_debug = [list(r.get('output', {}).keys()) for r in _rounds_debug] if isinstance(_rounds_debug, list) else []
            _rf_debug = [r.get('output', {}).get('record_file', '<MISSING>') for r in _rounds_debug] if isinstance(_rounds_debug, list) else []
            self._log(
                level='DEBUG',
                content=f"[update_algorithm_result_evaluation READ] result_id={result_id}, rounds_count={len(_rounds_debug)}, output_keys={_output_keys_debug}, record_file={_rf_debug}",
                task_id=task_id
            )
            if not isinstance(algo_result, dict):
                algo_result = {}

            # 通过 ACL 仓储获取维度评估结果（含 dimension_name）
            dim_results = self._task_data_repo.get_dimension_results_by_result_ids([int(result_id)])

            round_evals = {}
            for dr in dim_results:
                rn = dr.round_number
                if rn is None:
                    continue
                dim_name = dr.dimension_name or str(dr.dimension_id)
                dim_key_lower = dim_name.lower().replace(' ', '_').replace('-', '_')
                if rn not in round_evals:
                    round_evals[rn] = {}
                if dr.evaluation_status == EvaluationStatus.COMPLETED and dr.score is not None:
                    round_evals[rn][dim_key_lower] = dr.score

            rounds_list = algo_result.get('rounds', [])
            for round_idx, eval_data in round_evals.items():
                if round_idx < len(rounds_list):
                    rounds_list[round_idx]['evaluation'] = eval_data

            all_wer = []
            all_llm_judge = []
            for rd in rounds_list:
                ev = rd.get('evaluation', {})
                # 只丢 None/NaN/Inf，保留合法 0（WER=0%、LLM 评分=0）
                wer_value = to_finite_float(ev.get('wer')) if 'wer' in ev else None
                if wer_value is not None:
                    all_wer.append(wer_value)
                llm_value = to_finite_float(ev.get('llm_judge')) if 'llm_judge' in ev else None
                if llm_value is not None:
                    all_llm_judge.append(llm_value)

            aggregated = algo_result.get('aggregated', {})
            aggregated['avg_wer'] = round(sum(all_wer) / len(all_wer), 4) if all_wer else None
            aggregated['avg_llm_judge'] = round(sum(all_llm_judge) / len(all_llm_judge), 4) if all_llm_judge else None

            algo_result['rounds'] = rounds_list
            algo_result['aggregated'] = aggregated
            # DEBUG: 写回前检查 record_file
            _rf_write_dbg = [r.get('output', {}).get('record_file', '<MISSING>') for r in rounds_list]
            self._log(
                level='DEBUG',
                content=f"[update_algorithm_result_evaluation WRITE] result_id={result_id}, record_file={_rf_write_dbg}",
                task_id=task_id
            )

            # 通过 ACL 仓储更新 TestResult.algorithm_result
            self._task_data_repo.update_test_result_algorithm_result(
                int(result_id), _dumps(algo_result)
            )

            self._log(
                level='INFO',
                content=f"[aggregate] 更新完成: result_id={result_id}, avg_wer={aggregated.get('avg_wer')}, avg_llm_judge={aggregated.get('avg_llm_judge')}",
                task_id=task_id
            )
        except Exception as e:
            self._log(
                level='ERROR',
                content=f"[aggregate] 更新失败: result_id={result_id}, error={str(e)}",
                task_id=task_id
            )
            # INT-422：聚合回填失败不静默存活——升级为任务级告警（WARNING），
            # 避免"设计功能从未生效"这类缺陷无感存活；告警发送自身异常由 emit_alert 兜底。
            # EventManager 构造必须传 execution_engine（BaseEventManagerMixin.__init__ 必填），
            # 聚合器已持有 executor 引用；无参构造会在生产每次抛 TypeError 且被内层 except 吞掉
            # （审计 P1：TASK_ALERT 从未发布，正是"异常被吞、静默存活"反模式）。
            try:
                from shared.utils.event_manager import EventManager
                EventManager(self._executor).emit_alert(
                    task_id,
                    f"E2E 评估聚合回填失败: result_id={result_id}, error={str(e)}",
                    level='warning',
                )
            except Exception as alert_err:
                logger.warning("聚合回填失败告警发送失败（忽略）: %s", alert_err, exc_info=True)

    def update_test_result(self, result_id, algo_result, execution_status, response_time=0,
                           error_message=None, task_id=None, result_data_path=None,
                           result_type=None):
        """更新已存在的 TestResult 记录"""
        # DEBUG: 记录写入前的 algo_result 状态
        _rounds_dbg = algo_result.get('rounds', []) if isinstance(algo_result, dict) else []
        _out_keys_dbg = [list(r.get('output', {}).keys()) for r in _rounds_dbg]
        _rf_dbg = [r.get('output', {}).get('record_file', '<MISSING>') for r in _rounds_dbg]
        self._log(
            level='DEBUG',
            content=f"[update_test_result] result_id={result_id}, exec_status={execution_status}, output_keys={_out_keys_dbg}, record_file={_rf_dbg}, has_path={result_data_path is not None}",
            task_id=task_id
        )
        # 通过 ACL 仓储一次性更新终态字段（等价 V9.7.10 的单条 UPDATE：
        # algorithm_result / execution_status / response_time / error_message / result_data_path / result_type）
        self._task_data_repo.update_test_result_outcome(
            int(result_id),
            algorithm_result=_dumps(algo_result) if algo_result else None,
            execution_status=execution_status or None,
            response_time=int(response_time or 0),
            error_message=error_message,
            result_data_path=result_data_path,
            result_type=result_type,
        )

    def process_results(self, task_id, case_name, tc_rel_id, test_case_id, all_results, case_config=None,
                        case_reference_params=None, case_algorithm_params=None,
                        adjusted_case_reference_params=None, publish_event=True,
                        evaluation_expected=True, **kwargs):
        """处理 E2E 测试结果 — 更新 TaskCase 状态，提交非多轮场景的评估

        事件驱动改造: 完成后发布 CaseExecutionCompleted 事件到 Redis 事件总线，
        task_service 订阅后唤醒等待线程，替代 gRPC 同步通知的强依赖。

        publish_event：组执行时一次执行驱动多台设备、逐设备回写路由行；
        事件体不含 tc_rel_id，重复发布会让 task_service 消费侧重复唤醒/统计，
        因此只有组内最后一台设备回写时才发布（其余传 False）。

        evaluation_expected：本用例是否真的会提交评估（调用方按实际提交门控传入，
        见 finalization_mixin._finalize_rounds 的 _has_overall_dims/_has_round_dims）。
        为 False（评测关闭 / 无评估维度）时不会有任何评估回调，多轮收口必须就地把
        评估状态补写终态——否则 TaskCase 停留 evaluating 被引擎计入活跃评估集合，
        任务执行完成后永不收敛（INT-2285）。
        """
        algorithm_type = kwargs.get('algorithm_type', 'translation')
        precreated_result_id = kwargs.get('precreated_result_id')
        precomputed_execution_success = kwargs.get('precomputed_execution_success')

        def _publish_case_event(success):
            """发布用例执行完成事件到事件总线"""
            from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
            from shared.infrastructure.worker_context import get_worker_instance_id
            EventBus().publish(
                EventChannel.CASE_EVENTS,
                EventType.CASE_EXECUTION_COMPLETED if success else EventType.CASE_FAILED,
                {
                    'task_id': str(task_id),
                    'test_case_id': str(test_case_id),
                    'success': success,
                    'worker_instance_id': get_worker_instance_id(),
                }
            )

        if adjusted_case_reference_params:
            self._log(
                level='DEBUG',
                content=f"[process_results] using adjusted_case_reference_params: type={type(adjusted_case_reference_params)}",
                task_id=task_id
            )
            if isinstance(adjusted_case_reference_params, list):
                adjusted_ref_dict = {}
                for item in adjusted_case_reference_params:
                    if isinstance(item, dict):
                        code = item.get('code')
                        if code:
                            adjusted_ref_dict[code] = item
                self._log(
                    level='DEBUG',
                    content=f"[process_results] adjusted_ref_dict keys: {list(adjusted_ref_dict.keys())}",
                    task_id=task_id
                )
                case_reference_params = adjusted_ref_dict
            else:
                case_reference_params = adjusted_case_reference_params

        is_multi_round = any(r.get('round_number') is not None for r in all_results) if all_results else False
        self._log(level='DEBUG', content=f"[process_results] is_multi_round={is_multi_round}", task_id=task_id)

        try:
            # 通过 ACL 仓储查询 TaskCase
            tc_list = self._task_data_repo.get_task_case_by_ids(task_id, [str(test_case_id)])
            if not tc_list:
                return False

            if not all_results:
                # 没有采集到设备结果，更新 TaskCase 状态为 failed
                self._task_data_repo.update_task_case_status(
                    task_id, str(test_case_id),
                    status=derive_task_case_status(ExecutionStatus.FAILED, EvaluationStatus.FAILED),
                    execution_status=ExecutionStatus.FAILED,
                    evaluation_status=EvaluationStatus.FAILED,
                    error_message='没有采集到设备结果',
                    tc_rel_id=tc_rel_id,
                )
                return False

            if is_multi_round:
                # 多轮场景：algo_result 和 TestResult 已在循环后更新，整体评估已提交
                # 此处仅更新 TaskCase 状态
                execution_success = precomputed_execution_success if precomputed_execution_success is not None else all(
                    r.get('raw_results', {}).get('success', False) for r in all_results
                )

                result_id = precreated_result_id

                self._log(
                    level='DEBUG',
                    content=f"[process_results] 多轮 TaskCase 状态更新: result_id={result_id}, execution_success={execution_success}",
                    task_id=task_id,
                    test_case_id=test_case_id
                )

                if execution_success:
                    # INT-2285：未提交评估（评测关闭 / 无评估维度）时补写评估终态。
                    # 执行已完成但没有任何评估维度可提交 → evaluation_status=failed，
                    # 保留 execution_status=completed：既保证任务收敛（不留在活跃评估
                    # 集合），又让「重新评估失败用例」通道可用（补配维度后可重评）。
                    eval_status = (EvaluationStatus.PENDING if evaluation_expected
                                   else EvaluationStatus.FAILED)
                    if not evaluation_expected:
                        self._log(
                            level='INFO',
                            content=f"[process_results] 用例未提交评估（评测关闭或无维度），"
                                    f"评估状态就地收口: tc_rel_id={tc_rel_id}, "
                                    f"evaluation_status={eval_status}",
                            task_id=task_id,
                            test_case_id=test_case_id
                        )
                    self._task_data_repo.update_task_case_status(
                        task_id, str(test_case_id),
                        status=derive_task_case_status(ExecutionStatus.COMPLETED, eval_status),
                        execution_status=ExecutionStatus.COMPLETED,
                        evaluation_status=eval_status,
                        tc_rel_id=tc_rel_id,
                    )
                else:
                    self._task_data_repo.update_task_case_status(
                        task_id, str(test_case_id),
                        status=derive_task_case_status(ExecutionStatus.FAILED, EvaluationStatus.FAILED),
                        execution_status=ExecutionStatus.FAILED,
                        evaluation_status=EvaluationStatus.FAILED,
                        tc_rel_id=tc_rel_id,
                    )

                if publish_event:
                    _publish_case_event(execution_success)
                return execution_success
            else:
                result = self._executor._process_results_base(
                    task_id=task_id,
                    test_case_id=test_case_id,
                    all_results=all_results,
                    case_config=case_config,
                    case_reference_params=case_reference_params,
                    algorithm_type=algorithm_type,
                    device_id_field='device_id',
                    api_id_field='api_id'
                )

                execution_success = result['execution_success']
                all_eval_items = result['all_eval_items']
                case_params = result['case_params']

                # 通过 ACL 仓储更新 TaskCase 状态
                if execution_success:
                    # 无评估项可提交：评估状态置 failed（执行成功但未评估），
                    # 保留 execution_status=completed，便于补配维度后走失败重评。
                    eval_status = EvaluationStatus.FAILED if not all_eval_items else ''
                    self._task_data_repo.update_task_case_status(
                        task_id, str(test_case_id),
                        status=derive_task_case_status(ExecutionStatus.COMPLETED, eval_status or EvaluationStatus.PENDING),
                        execution_status=ExecutionStatus.COMPLETED,
                        evaluation_status=eval_status,
                        tc_rel_id=tc_rel_id,
                    )
                else:
                    self._task_data_repo.update_task_case_status(
                        task_id, str(test_case_id),
                        status=derive_task_case_status(ExecutionStatus.FAILED, EvaluationStatus.FAILED),
                        execution_status=ExecutionStatus.FAILED,
                        evaluation_status=EvaluationStatus.FAILED,
                        completed_at=now_cst().isoformat(),
                        tc_rel_id=tc_rel_id,
                    )

                if execution_success and all_eval_items:
                    ref_fields = E2ECalculationService.build_ref_fields(kwargs)

                    for item in all_eval_items:
                        self.log_case_result(
                            task_id, case_name, item['res'], ref_fields,
                            algorithm_type=algorithm_type, test_case_id=item['test_case_id']
                        )

                    for item in all_eval_items:
                        algo_result = item['res']

                        self._executor._evaluate_result(
                            task_id=task_id,
                            result_id=item['result_id'],
                            test_case_id=item['test_case_id'],
                            algo_result=algo_result,
                            case_config=case_params,
                            case_reference_params=case_reference_params,
                            algorithm_type=algorithm_type,
                            device_type=DeviceType.PHYSICAL.value,
                            case_algorithm_params=case_algorithm_params,
                            algorithm_params_col=kwargs.get('algorithm_params_col'),
                            round_number=item.get('round_number'),
                            tc_rel_id=tc_rel_id,
                        )

                if publish_event:
                    _publish_case_event(execution_success)
                return execution_success
        except Exception as e:
            self._log(
                level='ERROR',
                content=f"[process_results] gRPC 调用失败: error={str(e)}",
                task_id=task_id
            )
            return False

    def log_case_result(self, task_id, case_name, res, ref_fields, **kwargs):
        """记录用例结果日志"""
        algorithm_type = kwargs.pop('algorithm_type', 'translation')

        log_content = f"E2E 用例 {case_name}: " + \
                      self._executor._get_result_mapper().build_case_result_log(algorithm_type, res, ref_fields, **kwargs)

        self._log(
            level='INFO' if res.get('success', res.get('raw_results', {}).get('success', False)) else 'WARNING',
            content=log_content,
            task_id=task_id,
            test_case_id=kwargs.pop('test_case_id', None),
            device_id=res.get('device_id')
        )
