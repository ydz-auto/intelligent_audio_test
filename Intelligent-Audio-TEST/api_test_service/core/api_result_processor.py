"""API 结果处理：TestResult 创建/保存、评估提交、用例结果日志"""
import json
import logging
from datetime import datetime, timezone, timedelta

from shared.utils.dto_utils import dto_to_dict
from shared.utils.result_data_store import (
    write_result_data_file,
    write_reference_params_file,
    write_round_detail_file,
    split_result_data,
)
from shared.utils.status_constants import (
    RESULT_TYPE_API,
    ExecutionStatus,
    TaskCaseStatus,
    EvaluationStatus,
)
from shared.utils.query_utils import now_cst
from api_test_service.infrastructure.acl import (
    TaskDataAclRepositoryImpl,
    AlgorithmQueryAclRepositoryImpl,
    EvaluationAclRepositoryImpl,
)

logger = logging.getLogger(__name__)

# 跨服务出站 gRPC 经 ACL 仓储（返回 DTO），不返回 raw dict
_task_data_acl = TaskDataAclRepositoryImpl()
_algo_acl = AlgorithmQueryAclRepositoryImpl()
_evaluation_acl = EvaluationAclRepositoryImpl()


class APIResultProcessor:
    """API 结果处理器"""

    def __init__(self, executor):
        self._executor = executor

    @property
    def _log(self):
        return self._executor._log

    def create_test_result(self, task_id, test_case_id, api_config_id, success, error_msg,
                           algo_result_dict, latency, final_result_result, algorithm_type='translation',
                           tc_rel_id=None, reference_params=None):
        """创建测试结果记录

        INT-604：tc_rel_id 可选——多路由下按路由行精确回写 TaskCase。
        """
        self._log(level='DEBUG', category='database',
                  content=f"开始创建测试结果记录: task_id={task_id}, test_case_id={test_case_id}, "
                          f"api_config_id={api_config_id}, success={success}",
                  task_id=task_id, test_case_id=test_case_id, api_id=api_config_id)

        response_data = {
            "status_code": 200,
            "latency": latency,
            "raw_response": final_result_result.get('raw_response', '') if isinstance(final_result_result, dict) else '',
            "is_sentence_end": True,
            "is_session_end": True
        }

        try:
            response_time = int(latency) if latency is not None else None
        except (ValueError, TypeError):
            response_time = None

        algorithm_result = algo_result_dict if algo_result_dict else {}

        result_data_path = write_result_data_file(
            task_id, test_case_id, 'api', response_data,
            # 结果类型必须显式传入：response_data 无 result_type 键，取值为 None 时
            # 文件名恒为 result_data.json，与参考快照/落库口径（RESULT_TYPE_API）不一致
            result_type=RESULT_TYPE_API)
        self._write_reference_snapshot(
            task_id, test_case_id, api_config_id, algorithm_type,
            reference_params, result_data_path, result_type=RESULT_TYPE_API)
        lightweight_data, _ = split_result_data(response_data)

        algo_result = algorithm_result
        result_data = {
            'test_case_id': test_case_id,
            'device_id': None,
            'api_id': api_config_id,
            'algorithm_type': algorithm_type,
            'execution_status': ExecutionStatus.COMPLETED if success else ExecutionStatus.FAILED,
            'response_time': response_time,
            # JSON 列直接传 dict（json.dumps 会双重编码成字符串标量，读回即崩）
            'algorithm_result': algo_result if algo_result else None,
            'execution_steps': '[]',
            'result_data': json.dumps(lightweight_data, ensure_ascii=False),
            'result_data_path': result_data_path or None,
            'error_message': error_msg,
            'result_type': RESULT_TYPE_API,
        }

        result_id = None
        try:
            result_id = _task_data_acl.submit_result(task_id, result_data)
            self._log(level='DEBUG', category='database',
                      content=f"gRPC写入TestResult成功，result_id={result_id}",
                      task_id=task_id, test_case_id=test_case_id)
        except Exception as grpc_error:
            import traceback
            self._log(level='ERROR', category='database',
                      content=f"gRPC写入TestResult失败: {str(grpc_error)}\n{traceback.format_exc()}",
                      task_id=task_id, test_case_id=test_case_id)

        # 同步更新 TaskCase 状态（stopped 保护：任务停止后不回写状态、不广播事件，避免覆盖停止态）
        # INT-604：tc_rel_id 已知时按主键精确命中路由行（多路由下避免兄弟行被覆盖）
        tc_rel = None
        try:
            if tc_rel_id:
                tcs = [dto_to_dict(d) for d in _task_data_acl.get_task_case_by_ids(task_id)]
                tc_rel = next((tc for tc in tcs if tc.get('id') == tc_rel_id), None)
            else:
                tcs = [dto_to_dict(d) for d in _task_data_acl.get_task_case_by_ids(task_id)]
                tc_rel = next((tc for tc in tcs if str(tc.get('test_case_id')) == str(test_case_id)), None)
        except Exception as e:
            self._log(level='WARNING', category='database',
                      content=f"查询 TaskCase 失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)

        if tc_rel and tc_rel.get('execution_status') in [ExecutionStatus.STOPPED]:
            self._log(level='INFO', category='database',
                      content=f"任务已停止，跳过 TaskCase 状态回写: task_id={task_id}, test_case_id={test_case_id}",
                      task_id=task_id, test_case_id=test_case_id)
        else:
            try:
                if success:
                    _task_data_acl.update_task_case_status(
                        task_id=task_id,
                        case_id=test_case_id,
                        execution_status=ExecutionStatus.COMPLETED,
                        # 用例行耗时/轮次展示依赖 completed_at（多目标合并后按行汇总）
                        completed_at=now_cst().isoformat(),
                        tc_rel_id=tc_rel_id,
                    )
                else:
                    # INT-161：失败即用例终态、评估不会再提交——补写评估终态与
                    # 失败原因（对齐 _finalize_task_case_status 失败分支口径），
                    # 避免 evaluation_status 停留 pending 被主循环计入活跃评估
                    # 集合导致任务死等不收敛
                    _task_data_acl.update_task_case_status(
                        task_id=task_id,
                        case_id=test_case_id,
                        execution_status=ExecutionStatus.FAILED,
                        evaluation_status=EvaluationStatus.COMPLETED,
                        error_message=error_msg,
                        completed_at=now_cst().isoformat(),
                        tc_rel_id=tc_rel_id,
                    )
                if self._executor.execution_engine:
                    self._executor.execution_engine._emit_progress(task_id, force=True)
                    self._executor.execution_engine.notify_case_completed(task_id)
            except Exception as e:
                self._log(level='WARNING', category='database',
                          content=f"更新 TaskCase 状态失败: {e}",
                          task_id=task_id, test_case_id=test_case_id)

            # 发布用例执行完成事件到事件总线（异步通知 task_service）
            from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
            from shared.infrastructure.worker_context import get_worker_instance_id
            EventBus().publish(
                EventChannel.CASE_EVENTS,
                EventType.CASE_EXECUTION_COMPLETED if success else EventType.CASE_FAILED,
                {
                    'task_id': str(task_id),
                    'test_case_id': str(test_case_id),
                    'result_id': str(result_id) if result_id else None,
                    'success': success,
                    'worker_instance_id': get_worker_instance_id(),
                }
            )

        return result_id

    def evaluate_test_result(self, task_id, result_id, test_case_id, case_name, case_config,
                             algo_result_dict, algorithm_type='translation', device_type=None,
                             api_id=None):
        """评估测试结果 — 使用统一字段映射

        迁移后通过 gRPC 调用 task_service 的 ExecutionService.EvaluateCase。
        """
        self._log(level='INFO', category='evaluation',
                  content=f"开始评估API用例: {case_name}",
                  task_id=task_id, test_case_id=test_case_id)

        self._executor._handle_control(task_id)

        algorithm_result = algo_result_dict if algo_result_dict else {}
        case_params = case_config or {}
        algorithm_params = case_params.get('algorithm_params', case_params)
        reference_params = case_params.get('reference_params', {})

        full_case_params = {
            'algorithm_params': algorithm_params,
            'reference_params': reference_params,
            'algorithm_type': algorithm_type,
            # API 实例作用域：评估映射按本实例的策略 + 覆盖解析
            'api_id': api_id,
        }

        all_params = dto_to_dict(_algo_acl.extract_case_all_params(full_case_params)) or {}
        # 算法服务不可达时 ACL 回退 ExtractedCaseParamsDTO()（evaluation=None），
        # 键存在但值为 None，get 默认值不生效 → 显式 None 兜底（INT-119）
        eval_params = (all_params.get('evaluation') or {}) if isinstance(all_params, dict) else {}

        # 通过 ACL 仓储调用 evaluation_service 的 EvaluateCase
        _evaluation_acl.submit_evaluate_case(
            task_id=task_id,
            result_id=result_id,
            test_case_id=test_case_id,
            algorithm_result=algorithm_result,
            eval_params={**eval_params, 'algorithm_type': algorithm_type,
                         'device_type': device_type},
            device_type=device_type,
        )

        self._log(level='INFO', category='evaluation',
                  content=f"评估API用例已入队: {case_name}",
                  task_id=task_id, test_case_id=test_case_id)
        return True

    @staticmethod
    def _write_reference_snapshot(task_id, test_case_id, api_id, algorithm_type,
                                  reference_params, result_data_path, result_type):
        """API 路径把参考参数快照写入本地/OSS 结果目录（失败不阻断）。"""
        try:
            write_reference_params_file(
                task_id, test_case_id, 'api',
                {
                    'schema_version': 1,
                    'task_id': str(task_id),
                    'case_id': str(test_case_id),
                    'device_sn': 'api',
                    'api_id': api_id,
                    'algorithm_type': algorithm_type,
                    'result_type': result_type,
                    'source': 'api_executor',
                    'original_reference_params': reference_params,
                    'adjusted_reference_params': None,
                    'effective_rounds': None,
                    'captured_at': datetime.now(timezone.utc).isoformat(),
                },
                result_data_path=result_data_path,
            )
        except Exception:
            pass

    def create_multi_round_test_result(self, task_id, test_case_id, api_config_id,
                                       algorithm_type, aggregated, success,
                                       tc_rel_id=None, reference_params=None,
                                       rounds_detail=None):
        """为多轮会话创建单条测试结果记录，并回写 TaskCase 终态、通知执行引擎

        状态回写由 result_processor 统一负责（RealtimeSessionExecutor._refresh_progress
        契约）；评估提交仍由各执行器按「result_id 且全轮成功」条件发起。

        INT-604：tc_rel_id 传入时按路由行（TaskCase.id）精确回写，避免多
        路由任务（同用例 × 多 API）把终态写到兄弟行。
        """
        total_latency = aggregated.get('total_latency', 0)
        response_data = {
            "status_code": 200,
            "latency": total_latency,
            "raw_response": json.dumps(aggregated.get('session_summary', {})),
            "is_sentence_end": True,
            "is_session_end": True,
            "multi_round": True,
            "round_count": aggregated.get('round_count', 0)
        }

        try:
            response_time = int(total_latency * 1000)
        except (ValueError, TypeError):
            response_time = None

        result_data_path = write_result_data_file(
            task_id, test_case_id, 'api', response_data,
            # 结果类型必须显式传入：response_data 无 result_type 键，取值为 None 时
            # 文件名恒为 result_data.json，与参考快照/落库口径（RESULT_TYPE_API）不一致
            result_type=RESULT_TYPE_API)
        # Realtime 逐轮明细 + 原始帧：只落执行机本地冷存（不写 OSS），
        # 体积大（含音频 base64），不进入 result_data / algorithm_result
        detail_path = ''
        if rounds_detail is not None:
            detail_path = write_round_detail_file(
                task_id, test_case_id, 'api',
                {
                    'task_id': str(task_id),
                    'test_case_id': str(test_case_id),
                    'api_id': api_config_id,
                    'algorithm_type': algorithm_type,
                    'session_summary': aggregated.get('session_summary', {}),
                    'round_count': aggregated.get('round_count', 0),
                    'rounds': rounds_detail,
                })
        self._write_reference_snapshot(
            task_id, test_case_id, api_config_id, algorithm_type,
            reference_params, result_data_path, result_type=RESULT_TYPE_API)
        lightweight_data, _ = split_result_data(response_data)

        algo_result = aggregated.get('algorithm_result', {})

        error_msg = None
        if not success:
            failed_rounds = [r for r in algo_result.get('rounds', []) if not r.get('success')]
            # 失败原因优先取执行器聚合出的具体原因（A2 终审 F2）：流式道的传输级
            # 失败（连接失败 / 空闲超时 / 时长上限）没有失败轮次，只报「0 轮失败」
            # 会把排障引向错误方向。WS 会话不带该键，行为不变。
            error_msg = aggregated.get('error') or f"{len(failed_rounds)} 轮失败"

        result_data = {
            'test_case_id': test_case_id,
            'device_id': None,
            'api_id': api_config_id,
            'algorithm_type': algorithm_type,
            'execution_status': ExecutionStatus.COMPLETED if success else ExecutionStatus.FAILED,
            'response_time': response_time,
            # JSON 列直接传 dict（json.dumps 会双重编码成字符串标量，读回即崩）
            'algorithm_result': algo_result if algo_result else None,
            'execution_steps': json.dumps(algo_result.get('rounds', []), ensure_ascii=False),
            'result_data': json.dumps(lightweight_data, ensure_ascii=False),
            'result_data_path': result_data_path or None,
            'error_message': error_msg,
            'result_type': RESULT_TYPE_API,
        }

        result_id = None
        try:
            result_id = _task_data_acl.submit_result(task_id, result_data)
            self._log(level='INFO',
                      content=f"多轮会话测试结果已保存: result_id={result_id}, "
                              f"rounds={aggregated.get('round_count')}, success={success}, "
                              f"rounds_detail={detail_path or '-'}",
                      task_id=task_id, test_case_id=test_case_id, api_id=api_config_id)
        except Exception as e:
            error_msg = f"保存多轮会话测试结果失败: {e}"
            self._log(level='ERROR', content=error_msg,
                      task_id=task_id, test_case_id=test_case_id)

        # 终态回写 + 引擎通知（对齐单轮 create_test_result 链路）。收敛契约：
        # 执行器仅当「结果已保存且全轮成功」才提交评估，故回写 COMPLETED 当且仅当
        # 同一条件成立；否则 evaluation_status 同步补写终态（INT-42 同款语义），
        # 避免停留 pending 被计入活跃评估集合导致引擎死等、任务永不收敛
        self._finalize_task_case_status(
            task_id=task_id, test_case_id=test_case_id,
            success=bool(result_id) and bool(success),
            error_msg=error_msg, result_id=result_id, tc_rel_id=tc_rel_id)
        return result_id

    def _finalize_task_case_status(self, task_id, test_case_id, success, error_msg,
                                   result_id, tc_rel_id=None):
        """多轮会话终态回写：查 TaskCase → update_task_case_status → 引擎通知 → CASE_EVENTS

        stopped 保护：任务停止后不回写状态、不广播事件，避免覆盖停止态。
        """
        tc_rel = None
        try:
            tcs = [dto_to_dict(d) for d in _task_data_acl.get_task_case_by_ids(task_id)]
            if tc_rel_id:
                tc_rel = next((tc for tc in tcs if tc.get('id') == tc_rel_id), None)
            if tc_rel is None:
                tc_rel = next((tc for tc in tcs if str(tc.get('test_case_id')) == str(test_case_id)), None)
        except Exception as e:
            self._log(level='WARNING', category='database',
                      content=f"查询 TaskCase 失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)

        tc_rel_id = tc_rel.get('id') if tc_rel else tc_rel_id
        if tc_rel and tc_rel.get('execution_status') in [ExecutionStatus.STOPPED]:
            self._log(level='INFO', category='database',
                      content=f"任务已停止，跳过 TaskCase 状态回写: task_id={task_id}, test_case_id={test_case_id}",
                      task_id=task_id, test_case_id=test_case_id)
            return

        try:
            if success:
                _task_data_acl.update_task_case_status(
                    task_id=task_id,
                    case_id=test_case_id,
                    execution_status=ExecutionStatus.COMPLETED,
                    completed_at=now_cst().isoformat(),
                    tc_rel_id=tc_rel_id,
                )
            else:
                # 失败且评估不会被提交：评估状态补写终态，失败由 execution_status 承载
                _task_data_acl.update_task_case_status(
                    task_id=task_id,
                    case_id=test_case_id,
                    execution_status=ExecutionStatus.FAILED,
                    evaluation_status=EvaluationStatus.COMPLETED,
                    error_message=error_msg,
                    completed_at=now_cst().isoformat(),
                    tc_rel_id=tc_rel_id,
                )
            if self._executor.execution_engine:
                self._executor.execution_engine._emit_progress(task_id, force=True)
                self._executor.execution_engine.notify_case_completed(task_id)
        except Exception as e:
            self._log(level='WARNING', category='database',
                      content=f"更新 TaskCase 状态失败: {e}",
                      task_id=task_id, test_case_id=test_case_id)

        # 发布用例执行完成事件到事件总线（异步通知 task_service，唤醒等待线程）
        from shared.utils.redis_pubsub import EventBus, EventChannel, EventType
        from shared.infrastructure.worker_context import get_worker_instance_id
        EventBus().publish(
            EventChannel.CASE_EVENTS,
            EventType.CASE_EXECUTION_COMPLETED if success else EventType.CASE_FAILED,
            {
                'task_id': str(task_id),
                'test_case_id': str(test_case_id),
                'result_id': str(result_id) if result_id else None,
                'success': success,
                'worker_instance_id': get_worker_instance_id(),
            }
        )

    def update_task_case_failure(self, task_id, tc_rel_id, error_msg, utc_plus_8=None):
        """更新 TaskCase 为失败状态

        通过 ACL 仓储调用 task_service.TaskDataService：
        1. get_task_case_by_ids 查询 TaskCase（按 tc_rel_id 即主键匹配）
        2. 若未停止，则 update_task_case_status 更新为失败
        """
        if utc_plus_8 is None:
            utc_plus_8 = timezone(timedelta(hours=8))
        try:
            tcs = [dto_to_dict(d) for d in _task_data_acl.get_task_case_by_ids(task_id)]
            tc_rel = next((tc for tc in tcs if tc.get('id') == tc_rel_id), None)
            if not tc_rel:
                self._log(level='WARNING', content=f"找不到 TaskCase: {tc_rel_id}",
                          task_id=task_id)
                return
            if tc_rel.get('execution_status') in [ExecutionStatus.STOPPED]:
                return

            test_case_id = tc_rel.get('test_case_id')
            if not test_case_id:
                self._log(level='WARNING', content=f"TaskCase {tc_rel_id} 无 test_case_id",
                          task_id=task_id)
                return

            _task_data_acl.update_task_case_status(
                task_id=task_id,
                case_id=str(test_case_id),
                status=TaskCaseStatus.FAILED,
                execution_status=ExecutionStatus.FAILED,
                evaluation_status=EvaluationStatus.COMPLETED,
                error_message=error_msg,
                completed_at=now_cst().isoformat(),
                # INT-604：多路由下按路由行精确命中
                tc_rel_id=tc_rel_id,
            )
        except Exception as e:
            self._log(level='WARNING', content=f"更新 TaskCase 失败状态失败: {e}",
                      task_id=task_id)
