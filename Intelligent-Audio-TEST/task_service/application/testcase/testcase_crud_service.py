# -*- coding: utf-8 -*-
"""TestCaseCrudService — 测试用例核心 CRUD 应用服务。

将网关 TestCaseCommandService / TestCaseQueryService 的
业务逻辑下沉到 task_service，通过 gRPC TestCaseConfigService 暴露。

整改说明：
- 引入 Repository 模式，消除所有 session 直连 DB（参见 testcase_repository.py）
- 批量操作委托 testcase_batch_service.TestCaseBatchService
- 查询操作委托 testcase_query_service.TestCaseQueryService
- 模块级单例 testcase_crud_service 保持可用，方法签名与返回格式不变

约定：
- 所有方法返回 dict: {success, message, data, code?}
- 复杂参数通过 JSON dict 传递
- 网关侧负责 Pydantic 校验，此处仅处理业务逻辑
- 保留软删除模式（deleted=True + deleted_at）
- 跨域查询（Audio / Dimension）通过 repo 访问并加注释标记后续 gRPC 改造
"""
from __future__ import annotations

import copy
import json
import logging
import os
import uuid
from datetime import datetime, timezone, timedelta

from shared.utils.algorithm_association import AlgorithmExistenceCheckError
from shared.utils.query_utils import now_cst
from shared.utils.testcase_helpers import (
    ROUND_NUMBER_KEYS,
    build_ref_params_key,
    resolve_round_number,
)
from task_service.infrastructure.persistence.testcase_repository import testcase_repository
from task_service.application.testcase.testcase_batch_service import TestCaseBatchService
from task_service.application.testcase.testcase_query_service import TestCaseQueryService

logger = logging.getLogger(__name__)

_UTC_PLUS_8 = timezone(timedelta(hours=8))

# reference_params 文件存储到 OSS（ref_params bucket）
_REF_PARAMS_BUCKET = 'ref_params'


def _build_ref_params_key(case_id, round_number, filename=None):
    """构建参考参数 OSS key：{case_id}/{filename} 或 {case_id}/round_{round_number}.json

    INT-2246：round_number 来自用例 config 自由 dict，统一走 shared 白名单校验。
    """
    return build_ref_params_key(case_id, round_number, filename)


def _resolve_strategy_config(data, config, current_strategy_id=None, current_overrides=None):
    """INT-590：评估策略引用 + 覆盖（写时物化）。

    保存用例时合并策略 config 与用例级 strategy_overrides，解析结果写回
    config.dimensions / config.background_noise（下游 e2e/评估/报告零改动，
    任务创建快照天然含解析后配置）。strategy_id + overrides 另列落库由调用方完成。

    Returns:
        (error_message_or_None, strategy_id_or_None, overrides_or_None)
    """
    from task_service.domain.services.evaluation_strategy_merge import (
        evaluation_strategy_merge_service,
    )

    strategy_id = data.get('strategy_id')
    overrides = data.get('strategy_overrides')

    # 显式清空引用（空字符串）：保留当前 config 快照（P1 不回灌）
    if strategy_id is not None and str(strategy_id) == '':
        return None, None, None

    if not strategy_id:
        # 未传 strategy_id：沿用既有引用（用例编辑抽屉仅改音频/参数时不动策略）
        strategy_id = current_strategy_id
        if overrides is None:
            overrides = current_overrides

    if not strategy_id:
        return None, None, None

    if overrides is not None:
        err = evaluation_strategy_merge_service.validate_overrides(overrides)
        if err:
            return err, None, None

    from task_service.infrastructure.persistence.testcase_repository import testcase_repository
    strategy = testcase_repository.get_evaluation_strategy(strategy_id)
    if not strategy:
        return f"评估策略不存在或已删除: {strategy_id}", None, None

    resolved = evaluation_strategy_merge_service.resolve(strategy.config, overrides)
    if resolved.get('dimensions'):
        config['dimensions'] = resolved['dimensions']
    if resolved.get('background_noise'):
        config['background_noise'] = resolved['background_noise']
    return None, strategy_id, overrides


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
    total_params = 0
    for round_item in rounds:
        if not isinstance(round_item, dict):
            continue

        round_number = resolve_round_number(round_item, default=1)
        if round_number is None:
            raw = {key: round_item.get(key) for key in ROUND_NUMBER_KEYS if key in round_item}
            logger.warning("[ref_params] 非法 round_number，跳过该轮不写存储: case=%s raw=%r",
                           case_id, raw)
            continue

        round_params = _algo_repo.algo_generate_reference_params(test_case_config, round_item)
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
            total_params += len(round_params)
        except Exception as e:
            logger.warning(f"round {round_number}: failed to upload {_REF_PARAMS_BUCKET}/{oss_key}: {e}")

    test_case.reference_params = ref_params_list



class TestCaseCrudService:
    """测试用例核心 CRUD 应用服务。"""

    def __init__(self):
        self.repo = testcase_repository
        self._batch_service = TestCaseBatchService(self.repo)
        self._query_service = TestCaseQueryService(self.repo)

    # ==================== 写操作 ====================

    def create(self, data: dict) -> dict:
        """创建测试用例。

        Args:
            data: 已通过网关 Pydantic 校验的请求体 dict，包含：
                name, description, group_id/group, config, algorithm_type,
                tags, audios, dimensions, background_noise_*,
                algorithm_params 等

        Returns:
            {success, message, data, code?}
        """
        from shared.utils import testcase_helpers as common

        try:
            name = data.get('name')
            if not name:
                return {'success': False, 'message': '缺少必要字段: name', 'data': None, 'code': 400}

            # 算法关联守卫（1b63be8a9 评审 P1）：新增用例必须关联有效算法
            from shared.utils.algorithm_association import (
                normalize_algorithm_type,
                required_algorithm_error,
                validate_algorithm_type_exists,
            )
            algo_type = normalize_algorithm_type(data.get('algorithm_type'))
            if not algo_type:
                return {
                    'success': False,
                    'message': required_algorithm_error('algorithm_type', '新增用例'),
                    'data': None, 'code': 400,
                }
            algo_err = validate_algorithm_type_exists(
                algo_type, 'algorithm_type', '新增用例')
            if algo_err:
                return {'success': False, 'message': algo_err, 'data': None, 'code': 400}

            group_id = data.get('group_id')
            resolved_group = None
            if group_id is None and data.get('group'):
                group_name = data['group']
                group = self.repo.get_group_by_name(group_name)
                if group:
                    group_id = group.id if hasattr(group, 'id') else (group.get('id') if isinstance(group, dict) else None)
                    resolved_group = group
                else:
                    group_id = str(uuid.uuid4())
                    self.repo.create_group(
                        group_id, group_name, f"自动创建的分组: {group_name}",
                        # INT-566：自动建组继承用例可见性（默认 shared）
                        visibility=data.get('visibility'),
                    )

            # INT-423：私有分组非 owner 不允许在其下建用例（越权写入 → 403）。
            # 按分组名解析（resolved_group）与 group_id 直传两条路径均先取分组
            # 对象校验可见性；分组不存在沿用现状（不额外拦截）。
            # getattr 防御：既有测试替身 repo 未实现 get_group_by_id 时跳过校验
            #（生产 testcase_repository 恒有该方法，校验必达）。
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            group_to_check = resolved_group
            if group_to_check is None and group_id is not None:
                get_group_by_id = getattr(self.repo, 'get_group_by_id', None)
                if get_group_by_id is not None:
                    group_to_check = get_group_by_id(group_id)
            if group_to_check is not None:
                _uid, _is_admin = visibility_identity()
                try:
                    check_object_visible(group_to_check, _uid, _is_admin)
                except PermissionError as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            # SEC-11：显式传入 group_id 但分组不存在/已删除 → 400，
            # 不再创建无合法分组的悬空用例（测试替身 repo 无查询方法时跳过）。
            if group_id is not None and group_to_check is None:
                get_group_by_id = getattr(self.repo, 'get_group_by_id', None)
                if get_group_by_id is not None:
                    return {'success': False,
                            'message': f'分组不存在或已删除: {group_id}',
                            'data': None, 'code': 400}

            if group_id is None:
                return {'success': False, 'message': '缺少必要字段: group_id 或 group', 'data': None, 'code': 400}

            # 差异#2 收尾：用例是纯数据载体，不再接收/校验/存储 test_type；
            # 执行方式由任务侧被测设备类型（device_type）决定
            data.pop('test_type', None)

            # 构建 config
            config = data.get('config') or {}
            if common.has_rounds(config):
                merged_config = config.copy()
                for round_item in merged_config.get('rounds', []):
                    if isinstance(round_item, dict):
                        round_item.pop('algorithmParams', None)
                        round_item.pop('algorithm_params', None)
                        round_item.pop('referenceParamsPath', None)
                        round_item.pop('reference_params_path', None)
                        round_item.pop('interferers', None)
                device_error = self._process_case_devices(merged_config, from_rounds=True, common=common)
                if device_error is not None:
                    return {'success': False, 'message': device_error, 'data': None, 'code': 400}
            else:
                merged_config = config.copy() if config else {}
                if 'background_noise' not in merged_config:
                    bg_noise_audio_id = data.get('background_noise_id')
                    bg_noise_spl = data.get('background_noise_spl')
                    bg_noise_device_ids = data.get('background_noise_device_ids')
                    if bg_noise_audio_id is not None:
                        merged_config['background_noise'] = {
                            'audio_id': bg_noise_audio_id,
                            'spl': bg_noise_spl
                        }
                        if bg_noise_device_ids:
                            merged_config['background_noise']['device_ids'] = bg_noise_device_ids

                audios_result = self._process_case_audios(data, common)
                if audios_result is not None and isinstance(audios_result, str):
                    return {'success': False, 'message': audios_result, 'data': None, 'code': 400}
                if audios_result is not None:
                    merged_config['audios'] = audios_result

                dimensions_data = data.get('dimensions')
                if dimensions_data:
                    merged_config['dimensions'] = dimensions_data

                merged_config = common.convert_flat_config_to_rounds(merged_config)

            # INT-590：评估策略引用 + 覆盖（写时物化，解析结果并入 config.dimensions /
            # config.background_noise；strategy_id + overrides 另列落库）
            strategy_error, strategy_id_val, strategy_overrides_val = _resolve_strategy_config(
                data, merged_config)
            if strategy_error is not None:
                return {'success': False, 'message': strategy_error, 'data': None, 'code': 400}

            algo_params_col = data.get('algorithm_params')
            if algo_params_col:
                first = algo_params_col[0] if isinstance(algo_params_col[0], dict) else {}
                if 'round_number' not in first and 'params' not in first:
                    algo_params_col = [{'round_number': 1, 'params': algo_params_col}]

            try:
                tc_id = str(uuid.uuid4())
                new_tc = self.repo.create_testcase({
                    'id': tc_id,
                    'name': name,
                    'description': data.get('description'),
                    'group_id': group_id,
                    'config': merged_config,
                    'algorithm_params': algo_params_col,
                    'algorithm_type': algo_type,
                    'strategy_id': strategy_id_val,
                    'strategy_overrides': strategy_overrides_val,
                    # INT-566：新建用例透传请求可见性落库（仓储侧默认 shared）
                    'visibility': data.get('visibility'),
                })

                # 处理标签
                tags_data = data.get('tags')
                if tags_data:
                    self.repo.set_testcase_tags(new_tc, tags_data)

                # 刷新参考文本
                try:
                    _apply_reference_params_to_config(new_tc)
                except Exception as e:
                    logger.warning(f"刷新参考文本失败: {e}")

                # 用例版本化：创建即记录 r1 隐性修订并生成初始显式版本（日期时间命名）
                # 版本表缺失/异常时不阻断用例创建（如最小化单测建表集合）
                _init_version = None
                try:
                    from task_service.application.testcase.testcase_version_service import (
                        testcase_version_service,
                    )
                    from shared.models.database import get_db_session
                    _ver_svc = testcase_version_service
                    _create_source = data.get('change_source') or 'create'
                    _ver_svc.record_revision(
                        new_tc,
                        change_type='import' if _create_source == 'import' else 'create',
                        change_source=_create_source,
                        change_note=data.get('change_note') or '创建用例',
                    )
                    _init_version = _ver_svc.create_version_for_case(
                        get_db_session(), new_tc,
                        note=data.get('version_note') or '初始版本',
                    )
                except Exception as e:
                    logger.warning(f"创建用例修订/版本记录失败（不阻断保存）: {e}", exc_info=True)

                self.repo.commit()

                # INT-464 数据可见性：用例建后把引用音频 visibility 经 gRPC 同步过来
                try:
                    from task_service.application.testcase.audio_visibility_sync import (
                        sync_case_audio_visibility,
                    )
                    sync_case_audio_visibility(
                        tc_id,
                        data.get('visibility'),
                        merged_config,
                    )
                except Exception:
                    logger.warning("创建测试用例后同步音频可见性失败", exc_info=True)

                try:
                    from api_gateway.application.services.stats_cache import refresh_stats_cache
                    refresh_stats_cache()
                except Exception:
                    logger.warning("创建测试用例后刷新统计缓存失败", exc_info=True)

                return {
                    'success': True,
                    'message': '测试用例创建成功',
                    'data': {
                        'id': tc_id,
                        'revision_no': getattr(new_tc, 'current_revision_no', None),
                        'version_name': getattr(new_tc, 'current_version_name', None),
                        'version': _init_version,
                    },
                    'code': 201,
                }
            except Exception:
                self.repo.rollback()
                raise
        except AlgorithmExistenceCheckError as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 503}
        except Exception as e:
            logger.error(f"创建测试用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def update(self, tc_id: str, data: dict) -> dict:
        """更新测试用例。

        Args:
            tc_id: 测试用例 ID
            data: 已通过网关 Pydantic 校验的请求体 dict

        Returns:
            {success, message, data, code?}
        """
        from shared.utils import testcase_helpers as common

        try:
            tc = self.repo.get_testcase(tc_id)
            if not tc:
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}

            # 更新显式携带 algorithm_type 时校验非空与存在性（未携带=不改，兼容存量）
            if 'algorithm_type' in data and data.get('algorithm_type') is not None:
                from shared.utils.algorithm_association import (
                    normalize_algorithm_type,
                    required_algorithm_error,
                    validate_algorithm_type_exists,
                )
                normalized_algo = normalize_algorithm_type(data.get('algorithm_type'))
                if not normalized_algo:
                    return {
                        'success': False,
                        'message': required_algorithm_error(
                            'algorithm_type', '更新用例', empty=True),
                        'data': None, 'code': 400,
                    }
                algo_err = validate_algorithm_type_exists(
                    normalized_algo, 'algorithm_type', '更新用例')
                if algo_err:
                    return {'success': False, 'message': algo_err,
                            'data': None, 'code': 400}
                data = dict(data)
                data['algorithm_type'] = normalized_algo

            # INT-423：私有用例非 owner 更新返回 403
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            _uid, _is_admin = visibility_identity()
            try:
                check_object_visible(tc, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            # 用例版本化：旧数据首次写入前先补基线修订；可选乐观锁校验 base_revision_no
            from task_service.application.testcase.testcase_version_service import (
                testcase_version_service,
            )
            _ver_svc = testcase_version_service
            try:
                _ver_svc.ensure_baseline(tc, with_version=True)
            except Exception as e:
                logger.warning(f"补齐用例基线修订失败（不阻断保存）: {e}", exc_info=True)
            _base_rev = data.get('base_revision_no')
            if _base_rev is not None:
                try:
                    _base_rev_int = int(_base_rev)
                except (TypeError, ValueError):
                    _base_rev_int = None
                if _base_rev_int is not None and _base_rev_int != (tc.current_revision_no or 0):
                    return {
                        'success': False,
                        'message': '用例已被其他人修改，请刷新后重试',
                        'data': {
                            'current_revision_no': tc.current_revision_no,
                            'current_version_name': getattr(tc, 'current_version_name', None),
                        },
                        'code': 409,
                    }

            current_config = tc.config or {}

            # 更新基本字段
            group_id = data.get('group_id')
            group_to_check = None
            if group_id is None and data.get('group'):
                group_name = data['group']
                # INT-2242：get_group_by_name 已过滤软删分组——同名已删分组不复用，
                # 按名称自动建组（否则会挂到已删分组上）
                group = self.repo.get_group_by_name(group_name)
                if group:
                    group_id = group.id
                    group_to_check = group
                else:
                    group_id = str(uuid.uuid4())
                    self.repo.create_group(
                        group_id, group_name, f"自动创建的分组: {group_name}",
                        # INT-566：自动建组继承用例可见性（默认 shared）
                        visibility=data.get('visibility'),
                    )
            elif group_id is not None:
                # INT-2242：group_id 直传分支对齐 create——先取分组对象再校验，
                # 软删/不存在 → 404，他人私有 → 403。getattr 防御既有测试替身
                # repo（未实现该方法时跳过校验，生产仓储恒有）。
                get_group_by_id = getattr(self.repo, 'get_group_by_id', None)
                if get_group_by_id is not None:
                    group_to_check = get_group_by_id(group_id)
                    if group_to_check is None:
                        return {'success': False, 'message': '未找到目标分组',
                                'data': None, 'code': 404}

            if group_to_check is not None:
                try:
                    check_object_visible(group_to_check, _uid, _is_admin)
                except PermissionError as e:
                    return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            if group_id is not None:
                tc.group_id = group_id

            if data.get('name') is not None:
                tc.name = data['name']

            if data.get('description') is not None:
                tc.description = data['description']

            # 更新 config
            incoming_config = data.get('config')
            if incoming_config is not None:
                if common.has_rounds(incoming_config):
                    merged_config = incoming_config.copy()
                    for round_item in merged_config.get('rounds', []):
                        if isinstance(round_item, dict):
                            round_item.pop('algorithmParams', None)
                            round_item.pop('algorithm_params', None)
                            round_item.pop('referenceParamsPath', None)
                            round_item.pop('reference_params_path', None)
                            round_item.pop('interferers', None)
                else:
                    merged_config = common.convert_flat_config_to_rounds(incoming_config.copy())
            elif common.has_rounds(current_config):
                merged_config = current_config.copy()
                for round_item in merged_config.get('rounds', []):
                    if isinstance(round_item, dict):
                        round_item.pop('algorithmParams', None)
                        round_item.pop('algorithm_params', None)
                        round_item.pop('referenceParamsPath', None)
                        round_item.pop('reference_params_path', None)
                        round_item.pop('interferers', None)
            else:
                merged_config = common.convert_flat_config_to_rounds(current_config.copy())

            algo_params_col = data.get('algorithm_params')
            if algo_params_col:
                first = algo_params_col[0] if isinstance(algo_params_col[0], dict) else {}
                if 'round_number' not in first and 'params' not in first:
                    algo_params_col = [{'round_number': 1, 'params': algo_params_col}]
            if algo_params_col is not None:
                tc.algorithm_params = algo_params_col

            # 更新设备关联（背景噪声）
            bg_noise_audio_id = data.get('background_noise_id')
            bg_noise_spl = data.get('background_noise_spl')
            bg_noise_device_ids = data.get('background_noise_device_ids')
            if bg_noise_audio_id is not None:
                first_round = merged_config.get('rounds', [{}])[0]
                if isinstance(first_round, dict):
                    noise_cfg = {'audio_id': bg_noise_audio_id, 'spl': bg_noise_spl}
                    if bg_noise_device_ids:
                        noise_cfg['device_ids'] = bg_noise_device_ids
                    first_round['backgroundNoise'] = noise_cfg

            # INT-105 rounds 注入完整性：客户端携带 rounds 结构的 config 时，rounds
            # 即为唯一权威。GET 详情响应会把全部轮次音频拍平（附合成 id）、全部轮次
            # 维度去重后放在顶层 audios/dimensions 供展示；若原样回传详情，这两份
            # 聚合数据会被注入 round1，造成 round1 音频逐次累积膨胀并覆盖 round1
            # 单轮维度。故仅旧平面格式请求（未携带 rounds 结构）才把顶层字段注入 round1。
            legacy_flat_input = not (incoming_config is not None and common.has_rounds(incoming_config))

            # 更新音频关联
            audios_data = data.get('audios')
            if legacy_flat_input and audios_data is not None:
                for i, audio_item in enumerate(audios_data):
                    aid = audio_item.get('audio_id')
                    spl = audio_item.get('spl')
                    porder = audio_item.get('play_order')
                    pdid = common.normalize_optional_int(audio_item.get('playback_device_id'))
                    if aid is None or spl is None or porder is None:
                        return {'success': False, 'message': f"第 {i+1} 个音频配置缺少必要字段: audio_id, spl, play_order", 'data': None, 'code': 400}

                standard_audios = []
                for audio_item in audios_data:
                    standard_audios.append({
                        'audio_id': audio_item.get('audio_id'),
                        'spl': audio_item.get('spl'),
                        'playback_device_id': common.normalize_optional_int(audio_item.get('playback_device_id')),
                        'play_order': audio_item.get('play_order')
                    })
                first_round = merged_config.get('rounds', [{}])[0]
                if isinstance(first_round, dict):
                    first_round['audios'] = standard_audios

            # 处理 dimensions
            dimensions_data = data.get('dimensions')
            if legacy_flat_input and dimensions_data is not None:
                first_round = merged_config.get('rounds', [{}])[0]
                if isinstance(first_round, dict):
                    if 'evaluation' not in first_round:
                        first_round['evaluation'] = {}
                    first_round['evaluation']['dimensions'] = dimensions_data

            # 更新标签
            tags_data = data.get('tags')
            if tags_data is not None:
                self.repo.set_testcase_tags(tc, tags_data)

            # INT-590：评估策略引用 + 覆盖（写时物化，解析结果并入 config.dimensions /
            # config.background_noise；strategy_id + overrides 另列落库）。
            # 未传 strategy_id 时沿用既有引用（仅改音频/参数不动策略），
            # 显式传空字符串则清空引用（保留当前 config 快照，P1 不回灌）。
            strategy_error, strategy_id_val, strategy_overrides_val = _resolve_strategy_config(
                data, merged_config,
                current_strategy_id=getattr(tc, 'strategy_id', None),
                current_overrides=getattr(tc, 'strategy_overrides', None),
            )
            if strategy_error is not None:
                return {'success': False, 'message': strategy_error, 'data': None, 'code': 400}

            tc.strategy_id = strategy_id_val
            tc.strategy_overrides = strategy_overrides_val

            tc.config = merged_config

            # INT-464 跟随用例同步最小列：改用例时同步落可见性（供其他用例取最宽松聚合）
            if data.get('visibility') is not None:
                tc.visibility = data['visibility']

            algorithm_type = data.get('algorithm_type')
            need_refresh_reference = False

            if common.audios_changed(current_config, merged_config):
                need_refresh_reference = True

            if algorithm_type is not None and algorithm_type != tc.algorithm_type:
                need_refresh_reference = True
                tc.algorithm_type = algorithm_type

            if algo_params_col:
                old_params = common.get_algo_params_list_from_columns(tc.algorithm_params, 1)
                if not old_params:
                    old_params = common.get_algo_params_list_from_config(current_config)
                new_params = common.get_algo_params_list_from_columns(algo_params_col, 1)
                if common.has_overlap_param_changed(old_params, new_params):
                    need_refresh_reference = True

            tc.updated_at = now_cst()
            from shared.infrastructure.user_context import get_current_user_id
            tc.updated_by_user_id = get_current_user_id()

            if need_refresh_reference:
                try:
                    _apply_reference_params_to_config(tc)
                except Exception as e:
                    logger.warning(f"刷新参考文本失败: {e}")

            # 隐性审计修订（每次写入自动追加）；用户显式要求时才生成正式版本
            _change_note = data.get('change_note')
            _revision_info = None
            _created_version = None
            try:
                from shared.models.database import get_db_session
                self.repo.flush()
                _revision_info = _ver_svc.record_revision(
                    tc,
                    change_type='update',
                    change_source=data.get('change_source') or 'update',
                    change_note=_change_note,
                )
                if data.get('create_version'):
                    _created_version = _ver_svc.create_version_for_case(
                        get_db_session(), tc,
                        note=data.get('version_note') or _change_note,
                    )
            except Exception as e:
                logger.warning(f"用例修订/版本记录失败（不阻断保存）: {e}", exc_info=True)
                _created_version = None

            try:
                self.repo.commit()

                # INT-464 数据可见性：用例改后把引用音频 visibility 经 gRPC 同步过来。
                # 用例可见性优先取请求载荷（前端新建/编辑选择器），PO 列补齐
                # （INT-463）后回落读取，列缺失时按迁移默认 shared 聚合。
                try:
                    from task_service.application.testcase.audio_visibility_sync import (
                        sync_case_audio_visibility,
                    )
                    case_visibility = data.get('visibility')
                    if case_visibility is None:
                        case_visibility = getattr(tc, 'visibility', None)
                    sync_case_audio_visibility(
                        tc_id,
                        case_visibility,
                        merged_config,
                    )
                except Exception:
                    logger.warning("更新测试用例后同步音频可见性失败", exc_info=True)

                try:
                    from api_gateway.application.services.stats_cache import refresh_stats_cache
                    refresh_stats_cache()
                except Exception:
                    logger.warning("更新测试用例后刷新统计缓存失败", exc_info=True)

                return {
                    'success': True,
                    'message': '测试用例更新成功',
                    'data': {
                        'revision_no': getattr(tc, 'current_revision_no', None),
                        'revision': _revision_info,
                        'version': _created_version,
                        'version_name': getattr(tc, 'current_version_name', None),
                    },
                }
            except Exception:
                self.repo.rollback()
                raise
        except AlgorithmExistenceCheckError as e:
            return {'success': False, 'message': str(e), 'data': None, 'code': 503}
        except Exception as e:
            logger.error(f"更新测试用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def delete(self, tc_id: str) -> dict:
        """软删除测试用例。

        INT-423：私有用例非 owner 删除返回 403。
        """
        try:
            tc = self.repo.get_testcase(tc_id)
            if not tc:
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            _uid, _is_admin = visibility_identity()
            try:
                check_object_visible(tc, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            if not self.repo.soft_delete_testcase(tc_id):
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}

            try:
                self.repo.commit()

                try:
                    from api_gateway.application.services.stats_cache import refresh_stats_cache
                    refresh_stats_cache()
                except Exception:
                    logger.warning("删除测试用例后刷新统计缓存失败", exc_info=True)

                return {'success': True, 'message': '测试用例已删除', 'data': None}
            except Exception:
                self.repo.rollback()
                raise
        except Exception as e:
            logger.error(f"删除测试用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def copy(self, tc_id: str) -> dict:
        """复制测试用例。

        INT-423：私有用例非 owner 不允许复制（越权读取源数据 → 403）。
        """
        try:
            tc = self.repo.get_testcase(tc_id)
            if not tc:
                return {'success': False, 'message': '未找到原始测试用例', 'data': None, 'code': 404}
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            _uid, _is_admin = visibility_identity()
            try:
                check_object_visible(tc, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            # 算法关联守卫（1b63be8a9 评审 P3）：copy() 走创建守卫，存量
            # algorithm_type=None 旧用例不允许复制出无算法新用例；先校验再落库。
            from shared.utils.algorithm_association import (
                normalize_algorithm_type,
                validate_algorithm_type_exists,
            )
            algo_type = normalize_algorithm_type(getattr(tc, 'algorithm_type', None))
            if not algo_type:
                return {
                    'success': False,
                    'message': '源用例未关联算法（algorithm_type 为空）：'
                               '请先为源用例补充算法关联后再复制',
                    'data': None, 'code': 400,
                }
            try:
                algo_err = validate_algorithm_type_exists(
                    algo_type, 'algorithm_type', '复制用例')
            except AlgorithmExistenceCheckError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 503}
            if algo_err:
                return {'success': False, 'message': algo_err, 'data': None, 'code': 400}

            try:
                new_id = str(uuid.uuid4())
                new_tc = self.repo.create_testcase({
                    'id': new_id,
                    'name': f"{tc.name}_copy",
                    'description': tc.description,
                    'group_id': tc.group_id,
                    'config': tc.config.copy() if tc.config else {},
                    'algorithm_params': copy.deepcopy(tc.algorithm_params) if tc.algorithm_params else None,
                    'reference_params': copy.deepcopy(tc.reference_params) if tc.reference_params else None,
                    'algorithm_type': algo_type,
                    # INT-590：复制用例保留策略引用（config 已含解析后快照，引用列随拷贝）
                    'strategy_id': getattr(tc, 'strategy_id', None),
                    'strategy_overrides': copy.deepcopy(getattr(tc, 'strategy_overrides', None)),
                    # INT-566：复制用例继承源用例可见性
                    'visibility': getattr(tc, 'visibility', None),
                })

                for tag in tc.tags:
                    new_tc.tags.append(tag)

                try:
                    _apply_reference_params_to_config(new_tc)
                except Exception as e:
                    logger.warning(f"刷新参考文本失败: {e}")

                # 用例版本化：复制生成新用例 → r1 + 初始版本（表缺失/异常不阻断复制）
                try:
                    from task_service.application.testcase.testcase_version_service import (
                        testcase_version_service,
                    )
                    from shared.models.database import get_db_session
                    testcase_version_service.record_revision(
                        new_tc, change_type='copy', change_source='copy',
                        change_note=f'复制自用例 {tc_id}',
                    )
                    testcase_version_service.create_version_for_case(
                        get_db_session(), new_tc, note='初始版本',
                    )
                except Exception as e:
                    logger.warning(f"复制用例修订/版本记录失败（不阻断保存）: {e}", exc_info=True)

                self.repo.commit()

                # INT-464 数据可见性：复制用例同样触发引用音频可见性跟随同步
                try:
                    from task_service.application.testcase.audio_visibility_sync import (
                        sync_case_audio_visibility,
                    )
                    sync_case_audio_visibility(
                        new_id,
                        getattr(tc, 'visibility', None),
                        new_tc.config,
                    )
                except Exception:
                    logger.warning("复制测试用例后同步音频可见性失败", exc_info=True)

                return {'success': True, 'message': '测试用例复制成功', 'data': {'id': new_id}, 'code': 201}
            except Exception:
                self.repo.rollback()
                raise
        except Exception as e:
            logger.error(f"复制测试用例失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    def update_ref_params(self, tc_id: str, round_number: int, data: dict) -> dict:
        """更新指定用例指定轮的参考参数文件。

        INT-1645：路径以 reference_params 独立列为准（config.rounds[] 兜底）
        并归一化；无路径的轮按规范 key 新建；读写统一走存储抽象（不再对宿主
        绝对路径直接 open()）；写入成功后把实际落点 upsert 回独立列。
        """
        from task_service.infrastructure.oss.ref_params_store import (
            build_ref_params_path, normalize_ref_params_path, resolve_round_ref_path,
            to_round_number, upsert_round_ref_path, write_ref_params,
        )
        from task_service.infrastructure.acl.algorithm_acl_repository import AlgorithmRepository
        _algo_repo = AlgorithmRepository()

        try:
            tc = self.repo.get_testcase(tc_id)
            if not tc:
                return {'success': False, 'message': '未找到测试用例', 'data': None, 'code': 404}

            # INT-423：私有用例非 owner 更新参考参数返回 403
            from task_service.infrastructure.visibility_context import (
                check_object_visible, visibility_identity,
            )
            _uid, _is_admin = visibility_identity()
            try:
                check_object_visible(tc, _uid, _is_admin)
            except PermissionError as e:
                return {'success': False, 'message': str(e), 'data': None, 'code': 403}

            new_ref_params = data.get('referenceParams')
            if new_ref_params is None:
                return {'success': False, 'message': '缺少 referenceParams 字段', 'data': None, 'code': 400}
            if not isinstance(new_ref_params, list):
                return {'success': False, 'message': 'referenceParams 必须为数组', 'data': None, 'code': 400}

            new_ref_params = _algo_repo.algo_get_all_reference_params(new_ref_params)
            if not isinstance(new_ref_params, list):
                return {'success': False, 'message': '参考参数归一化失败', 'data': None, 'code': 500}

            round_number = to_round_number(round_number)
            round_exists, raw_path = resolve_round_ref_path(tc, round_number)
            if not round_exists:
                return {'success': False, 'message': f"未找到第 {round_number} 轮", 'data': None, 'code': 404}

            ref_path = (normalize_ref_params_path(raw_path) if raw_path
                        else build_ref_params_path(tc_id, round_number))

            try:
                stored_path = write_ref_params(ref_path, new_ref_params)
            except Exception as e:
                logger.error(f"写入参考参数文件失败 {ref_path}: {e}", exc_info=True)
                return {
                    'success': False,
                    'message': f"写入参考参数文件失败: {ref_path}: {str(e)}",
                    'data': None,
                    'code': 500,
                }

            # 只回写独立列，不把路径写回 config.rounds（卡面 §六.4）
            tc.reference_params = upsert_round_ref_path(
                tc.reference_params, round_number, stored_path)
            try:
                from task_service.application.testcase.testcase_version_service import (
                    testcase_version_service,
                )
                testcase_version_service.ensure_baseline(tc, with_version=True)
                testcase_version_service.record_revision(
                    tc, change_type='update', change_source='update_ref_params',
                    change_note=data.get('changeNote') or data.get('change_note'),
                )
            except Exception as e:
                logger.warning(f"参考参数更新记录修订失败（不阻断保存）: {e}", exc_info=True)
            self.repo.commit()

            return {
                'success': True,
                'message': '参考参数更新成功',
                'data': {
                    'roundNumber': round_number,
                    'referenceParamsPath': stored_path,
                    'referenceParams': new_ref_params
                }
            }
        except Exception as e:
            logger.error(f"更新参考参数失败: {e}", exc_info=True)
            return {'success': False, 'message': str(e), 'data': None, 'code': 500}

    # ==================== 委托：批量操作 ====================

    def batch_action(self, data: dict) -> dict:
        """批量操作（委托 TestCaseBatchService）。"""
        return self._batch_service.batch_action(data)

    # ==================== 委托：读操作 ====================

    def list_testcases(self, page=1, per_page=10, keyword=None, tag=None,
                       group_id=None, algorithm_type=None,
                       view=None, include_deleted=False, dimension_id=None,
                       favorite=False, only_deleted=False, user_id=None,
                       lab_ids=None, visibility=None) -> dict:
        """查询测试用例列表（委托 TestCaseQueryService）。

        favorite/only_deleted/user_id（INT-141）：收藏/回收站过滤，
        user_id 为当前操作人（x-user-id metadata），必须透传给查询服务。
        dimension_id（INT-193）：评估维度过滤。
        lab_ids（INT-539）：按实验室过滤（含通用用例；None/空 = 不过滤）。
        visibility（INT-466）：可见性筛选（shared/private；None=全部）。
        """
        return self._query_service.list_testcases(
            page=page, per_page=per_page, keyword=keyword, tag=tag,
            group_id=group_id,
            algorithm_type=algorithm_type, view=view,
            include_deleted=include_deleted, dimension_id=dimension_id,
            favorite=favorite, only_deleted=only_deleted, user_id=user_id,
            lab_ids=lab_ids,
            visibility=visibility,
        )

    def get_testcase_detail(self, tc_id: str) -> dict:
        """获取单个测试用例详情（委托 TestCaseQueryService）。"""
        return self._query_service.get_testcase_detail(tc_id)

    def get_testcase_details_by_ids(self, ids, include_deleted: bool = False) -> dict:
        """按 ID 列表批量取详情（INT-2313，委托 TestCaseQueryService）。

        INT-2323：`include_deleted` 仅透传签名、接收但无效（§3.7.5 回收站用例
        不导出），由查询服务恒按 `deleted=False` 取数。
        """
        return self._query_service.get_testcase_details_by_ids(
            ids, include_deleted=include_deleted)

    def get_testcase_stats(self) -> dict:
        """获取测试用例统计信息（委托 TestCaseQueryService）。"""
        return self._query_service.get_testcase_stats()

    def get_testcase_tags(self) -> dict:
        """获取所有标签名列表（委托 TestCaseQueryService）。"""
        return self._query_service.get_testcase_tags()

    def fetch_case_ids(self, data: dict) -> dict:
        """按筛选条件返回全量用例ID（不分页，委托 TestCaseQueryService）。"""
        return self._query_service.fetch_case_ids(data)

    def get_testcase_ref_params(self, tc_id: str, round_number: int) -> dict:
        """获取指定用例指定轮的参考参数文件内容（委托 TestCaseQueryService）。"""
        return self._query_service.get_testcase_ref_params(tc_id, round_number)

    # ==================== 内部辅助 ====================

    @staticmethod
    def _process_case_audios(data, common):
        """处理音频关联，返回标准音频列表或 error message string 或 None

        差异#2 收尾：E2E 一致性校验由配置形态承载 —— 任一音频指定了
        playback_device_id（物理执行形态）时，全部音频必须指定。
        """
        audios_data = data.get('audios')
        if not audios_data:
            return None
        normalized = [
            (item, common.normalize_optional_int(item.get('playback_device_id')))
            for item in audios_data
        ]
        has_playback = any(pdid for _, pdid in normalized)
        for i, (audio_item, pdid) in enumerate(normalized):
            aid = audio_item.get('audio_id')
            spl = audio_item.get('spl')
            porder = audio_item.get('play_order')
            if aid is None or spl is None or porder is None:
                return f"第 {i+1} 个音频配置缺少必要字段: audio_id, spl, play_order"
            if has_playback and not pdid:
                return f"第 {i+1} 个音频配置为 E2E（物理执行）形态用例，必须指定 playback_device_id"
        standard_audios = []
        for audio_item in audios_data:
            standard_audios.append({
                'audio_id': audio_item.get('audio_id'),
                'spl': audio_item.get('spl'),
                'playback_device_id': common.normalize_optional_int(audio_item.get('playback_device_id')),
                'play_order': audio_item.get('play_order')
            })
        return standard_audios

    @staticmethod
    def _process_case_devices(merged_config, from_rounds=False, common=None):
        """处理设备关联验证，返回 error message 或 None

        差异#2 收尾：由配置形态承载 —— rounds 中任一音频携带
        playback_device_id（物理执行形态）时，全部音频必须指定。
        """
        if not from_rounds:
            return None
        all_audios = [
            (rn, ai, audio_item)
            for rn, round_item in enumerate(merged_config.get('rounds', []), 1)
            if isinstance(round_item, dict)
            for ai, audio_item in enumerate(round_item.get('audios', []), 1)
            if isinstance(audio_item, dict)
        ]
        if any(audio_item.get('playback_device_id') for _, _, audio_item in all_audios):
            for rn, ai, audio_item in all_audios:
                if not audio_item.get('playback_device_id'):
                    return f"第{rn}轮第{ai}个音频配置为 E2E（物理执行）形态用例，必须指定 playback_device_id"
        return None


# 模块级单例
testcase_crud_service = TestCaseCrudService()
