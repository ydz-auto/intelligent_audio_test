# -*- coding: utf-8 -*-
"""测试用例参考参数刷新辅助 Mixin — TestCaseReferenceRefreshMixin。

从 testcase_batch_service.py 按职责拆分，承担参考参数相关的模块级辅助函数：
- OSS key 构建（_build_ref_params_key）
- 逐轮生成参考参数并写入 OSS（_apply_reference_params_to_config）
- 批量刷新动作（_batch_refresh_reference，含超阈值异步任务提交）

由 TestCaseBatchService 组合复用，不单独实例化。
"""
from __future__ import annotations

import json
import logging

from shared.utils.query_utils import now_cst
from shared.utils.testcase_helpers import (
    ROUND_NUMBER_KEYS,
    build_ref_params_key,
    get_algorithm_params_dict_for_columns,
    resolve_round_number,
)

logger = logging.getLogger(__name__)

# reference_params 文件存储到 OSS（ref_params bucket）
_REF_PARAMS_BUCKET = 'ref_params'


def _build_ref_params_key(case_id, round_number, filename=None):
    """构建参考参数 OSS key：{case_id}/{filename} 或 {case_id}/round_{round_number}.json

    INT-2246：round_number 来自用例 config 自由 dict，统一走 shared 白名单校验。
    """
    return build_ref_params_key(case_id, round_number, filename)


def _log_invalid_round(case_id, round_item) -> None:
    """非法轮次号告警（只打原始值，避免整段配置刷日志）。"""
    raw = {key: round_item.get(key) for key in ROUND_NUMBER_KEYS if key in round_item}
    logger.warning("[ref_params] 非法 round_number，跳过该轮不写存储: case=%s raw=%r",
                   case_id, raw)


def _apply_reference_params_to_config(test_case) -> None:
    """为 test_case 逐轮生成参考参数并写入 OSS，路径存入 reference_params 独立列。

    替代 ReferenceParamsGenerator.apply_to_config，改为通过 gRPC 调用
    algorithm_service 生成每轮参考参数，存储逻辑仍在 task_service 本地完成。
    """
    if not test_case:
        return

    config = test_case.config or {}
    rounds = config.get('rounds', [])

    if not rounds:
        return

    from task_service.infrastructure.acl.algorithm_acl_repository import AlgorithmRepository
    _algo_repo = AlgorithmRepository()

    case_id = getattr(test_case, 'id', '') or str(id(test_case))

    # 构建传入 gRPC 的 test_case_config（algorithm_type / config）
    test_case_config = {
        'algorithm_type': getattr(test_case, 'algorithm_type', None),
        'config': config,
    }

    ref_params_list = []
    for round_item in rounds:
        if not isinstance(round_item, dict):
            continue

        round_number = resolve_round_number(round_item, default=1)
        if round_number is None:
            _log_invalid_round(case_id, round_item)
            continue

        # 新数据的 algorithm_params 在独立列（按轮分组），rounds[] 不再携带；
        # 不按轮回填会导致 overlap_rate/overlap_time 恒为 0，参考时间轴退化成顺序播放。
        round_input = dict(round_item)
        round_algo_params = get_algorithm_params_dict_for_columns(
            getattr(test_case, 'algorithm_params', None), round_number)
        if round_algo_params:
            round_input['algorithm_params'] = round_algo_params

        round_params = _algo_repo.algo_generate_reference_params(test_case_config, round_input)
        if not round_params:
            continue

        round_params = _algo_repo.algo_get_all_reference_params(round_params)

        oss_key = _build_ref_params_key(case_id, round_number)

        try:
            from shared.infrastructure.storage import storage_save_bytes
            data = json.dumps(round_params, ensure_ascii=False, indent=2).encode('utf-8')
            stored_path = storage_save_bytes(data, _REF_PARAMS_BUCKET, oss_key,
                                             content_type='application/json')
            ref_params_list.append({
                'round_number': round_number,
                'reference_params_path': stored_path
            })
        except Exception as e:
            logger.warning(f"round {round_number}: failed to upload {_REF_PARAMS_BUCKET}/{oss_key}: {e}")

    test_case.reference_params = ref_params_list


class TestCaseReferenceRefreshMixin:
    """测试用例参考参数刷新 Mixin。"""

    def _batch_refresh_reference(self, data, common=None):
        """批量刷新参考参数（超过阈值时提交异步任务）。

        INT-463：取数后逐行可见性过滤——私有非 owner 用例跳过，不整批放行；
        异步提交的 case_ids 同样只含可见行（后台任务无用户上下文，可见性
        在用户请求入口处已裁定）。
        """
        ids = data.get('ids', [])
        round_mode = data.get('round_mode') or 'all'
        round_numbers = data.get('round_numbers') or []
        logger.info(f"[refresh_reference] 开始处理, ids: {ids}, round_mode: {round_mode}, round_numbers: {round_numbers}")

        from task_service.application.testcase.testcase_batch_config_update_mixin import (
            _filter_visible_testcases,
        )
        test_cases = _filter_visible_testcases(self.repo.list_testcases_by_ids(ids))
        visible_ids = [tc.id for tc in test_cases]

        from task_service.config.config import Config
        if len(ids) > Config.REFERENCE_REFRESH_ASYNC_THRESHOLD:
            from task_service.application.testcase.reference_refresh_task import submit_reference_refresh_task
            task_id = submit_reference_refresh_task(
                visible_ids,
                refresher=lambda tc: _apply_reference_params_to_config(tc),
            )
            return {
                'task_id': task_id,
                'message': f'已提交异步刷新任务，预计处理 {len(test_cases)} 个用例'
            }
        else:
            updated_count = 0
            for tc in test_cases:
                try:
                    _apply_reference_params_to_config(tc)
                    tc.updated_at = now_cst()
                    updated_count += 1
                except Exception as e:
                    logger.error(f"[refresh_reference] 处理用例 {tc.id} 失败: {e}")
            try:
                from task_service.application.testcase.testcase_version_service import (
                    testcase_version_service,
                )
                for tc in test_cases:
                    testcase_version_service.record_revision(
                        tc, change_type='batch_update',
                        change_source='batch:refresh_reference',
                        change_note=data.get('change_note') or '批量刷新参考参数',
                    )
            except Exception:
                logger.warning("[refresh_reference] 记录用例修订失败", exc_info=True)
            self.repo.commit()
            return f"已成功刷新 {updated_count} 个用例的参考参数"
