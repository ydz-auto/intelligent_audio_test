# -*- coding: utf-8 -*-
"""EvaluationCommandService — 评估维度写操作应用服务（聚合模块，P4-4 大文件拆分）。

原单文件 791 行，已按职责拆分为 4 个内部模块，本文件保持
`from evaluation_service.application.commands.evaluation_command_service import ...`
的全部导入路径不变：

- _command_utils.py：响应构造 / JSON 字段解析 / 事件发布 / 关联算法载荷解析 / 常量
- _category_commands_mixin.py：CategoryCommandsMixin — 分类写操作
- _dimension_params_mixin.py：DimensionParamsMixin — 输入参数 / 输出字段 /
  ParamMapping / body_template 的公共同步逻辑
- _dimension_ops_mixin.py：DimensionOpsMixin — Dimension 辅助写操作
  （删除/批量/评分/健康探测/规则校验/子维度继承/公共子步骤）

本文件仅保留 create_dimension / update_dimension 主流程编排（<50 行/方法）。

约定：
- 所有方法返回 dict: {success, message, data, code?}
- 通过 self.repo 调用 Repository，不直连 DB
- 保留软删除模式（deleted=True + deleted_at）
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from shared.infrastructure.user_context import get_current_user_id
from shared.models.database import end_read_transaction
from shared.utils.algorithm_association import AlgorithmExistenceCheckError
from shared.utils.query_utils import now_cst

from evaluation_service.domain.repositories.evaluation_repository_abc import (
    EvaluationRepositoryABC,
)
from evaluation_service.infrastructure.persistence.evaluation_repository import (
    DIMENSION_SORT_STEP,
    evaluation_repository,
)
from evaluation_service.application.commands._command_utils import (
    DIMENSION_MODEL_FIELDS,
    command_ok,
    command_error,
    check_visible_or_error,
    extract_associated_relations,
    get_default_algorithm_type,
    parse_visibility,
    publish_dimension_config_changed,
)
from evaluation_service.application.commands._category_commands_mixin import (
    CategoryCommandsMixin,
)
from evaluation_service.application.commands._dimension_ops_mixin import (
    DIMENSION_TYPE_MAIN,
    DimensionOpsMixin,
)

logger = logging.getLogger(__name__)

# 关联算法载荷「未携带」哨兵：与显式空列表（清空关联）区分（INT-2355）
_UNSET = object()


def _refresh_stats_cache(op_name: str):
    """写操作后刷新统计缓存（api_gateway 提供的旁路优化，失败降级忽略）"""
    try:
        from api_gateway.application.services.stats_cache import refresh_stats_cache
        refresh_stats_cache()
    except Exception:
        logger.warning(f"{op_name}后刷新统计缓存失败", exc_info=True)


class EvaluationCommandService(CategoryCommandsMixin, DimensionOpsMixin):
    """评估维度写操作应用服务（CQRS Command）。

    Category 写操作复用 CategoryCommandsMixin；
    Dimension 参数同步/辅助写操作复用 DimensionOpsMixin（内含 DimensionParamsMixin）。
    """

    # 供 DimensionOpsMixin 使用的可赋值字段清单（向后兼容旧类属性名）
    _DIMENSION_MODEL_FIELDS = DIMENSION_MODEL_FIELDS

    def __init__(self, repo: EvaluationRepositoryABC = None):
        self.repo = repo or evaluation_repository

    def _refresh_stats_cache(self, op_name: str):
        """实例级包装：供 Mixin 内复用统计缓存刷新"""
        _refresh_stats_cache(op_name)

    # ==================== Dimension 写操作主流程 ====================

    def create_dimension(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """创建评分维度。"""
        if not data or 'name' not in data:
            return command_error('缺少名称(name)', code=400)

        # INT-423 新建可见性：可指定 private/shared，非法值 400
        if 'visibility' in data:
            vis, verr = parse_visibility(data.get('visibility'))
            if verr:
                return verr
            data['visibility'] = vis

        err = self._parse_dimension_payload(data, strict_rule=False)
        if err:
            return err

        try:
            create_data = self._extract_model_fields(data)
            # 显式携带新建可见性（不入 DIMENSION_MODEL_FIELDS：更新路径经 payload
            # 不得改可见性——可见性修改走专用 share 端点 INT-466）
            create_data['visibility'] = data.get('visibility') or 'shared'

            # ===== 算法关联守卫（1b63be8a9 评审 P1） =====
            # 主维度新建必须关联至少一个算法（前端守卫的服务端兜底）；子维度可继承父
            # 维度配置、不强制。先校验再落库，失败不产生任何写入。
            effective_type = create_data.get('dimension_type') or (
                'sub' if create_data.get('parent_dimension_id') else DIMENSION_TYPE_MAIN)
            associated_present = False
            raw_associated = None
            for key in ('associatedAlgorithms', 'associated_algorithms'):
                if key in data:
                    associated_present = True
                    raw_associated = data.get(key)
                    break
            if raw_associated is not None and not isinstance(raw_associated, list):
                return command_error(
                    'associated_algorithms 必须为数组：请传入关联算法列表', code=400)
            relations = extract_associated_relations(raw_associated or [])
            if effective_type == DIMENSION_TYPE_MAIN and not relations:
                from shared.utils.algorithm_association import required_algorithm_error
                return command_error(required_algorithm_error(
                    'associated_algorithms', '新建主维度',
                    empty=associated_present), code=400)
            from shared.utils.algorithm_association import validate_algorithm_type_exists
            for rel in relations:
                algo_err = validate_algorithm_type_exists(
                    rel.get('algorithm_type'), 'associated_algorithms', '新建主维度')
                if algo_err:
                    return command_error(algo_err, code=400)

            # 未指定排序时，按层级追加到末尾（主/子分段编码，对齐旧库）：
            # 有父维度 → 挂到父维度段内末尾；否则主维度新开一段（段末 + SORT_STEP）
            if 'sort_order' not in create_data or create_data.get('sort_order') is None:
                parent_id = create_data.get('parent_dimension_id')
                if parent_id:
                    create_data['sort_order'] = self.repo.max_sub_sort_order(parent_id) + 1
                else:
                    create_data['sort_order'] = (
                        self.repo.max_main_sort_order() + DIMENSION_SORT_STEP)

            new_dim = self.repo.create_dimension(create_data)

            # 关联算法（gRPC 同步：先清空再插入）
            self.repo.sync_relations(new_dim.id, relations)

            # 参数与 ParamMapping 同步（input + output）
            # INT-2355：未关联任何算法时 algo_type 为 None → 不写任何映射
            err = self._sync_dimension_params(
                new_dim.id, data, get_default_algorithm_type(relations), update_mode=False)
            if err:
                # INT-1691：此处已有未提交的新建行，返回前必须回滚，不能留 pending 写
                self.repo.rollback()
                return err

            self._sync_dimension_body_template(new_dim, data)

            self.repo.commit()
            self._refresh_stats_cache("创建评分维度")
            publish_dimension_config_changed('create', dim_id=new_dim.id)

            return command_ok('评分维度创建成功', data={'id': new_dim.id}, code=201)
        except AlgorithmExistenceCheckError as e:
            self.repo.rollback()
            return command_error(str(e), code=503)
        except Exception as e:
            self.repo.rollback()
            logger.error(f"创建评分维度失败: {e}")
            return command_error(str(e))
        finally:
            # INT-1691：读后写的复合流程已在 commit/rollback 收口；此处兜底
            # 提前返回（400/403/404）留下的只读事务（有 pending 写时不回滚）
            end_read_transaction()

    def update_dimension(self, dim_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
        """更新评分维度。"""
        try:
            dim = self.repo.get_dimension(dim_id)
            if not dim or dim.deleted:
                return command_error('未找到评分维度', code=404)
            # INT-423 命令侧 owner 校验：私有维度非 owner 更新 403
            err = check_visible_or_error(dim.created_by_user_id, dim.visibility)
            if err:
                return err

            # INT-466：可见性切换（None 不更新；值校验对齐 Visibility 二值）。
            # Dimension 模型可赋值字段不含 visibility（走专用 share 端点），此处显式处理。
            if data.get('visibility') is not None:
                vis, verr = parse_visibility(data['visibility'])
                if verr:
                    return verr
                dim.visibility = vis

            err = self._parse_dimension_payload(data)
            if err:
                return err

            # 关联算法（payload 未携带时不改关联；显式空列表 = 清空关联）
            # INT-2355：区分「未携带」与「空列表」，后者此前被 `or` 吞掉成
            # None，既不清关联也不该写映射。
            raw_associated = _UNSET
            for key in ('associatedAlgorithms', 'associated_algorithms'):
                if key in data:
                    raw_associated = data.get(key)
                    break
            relations = None
            if raw_associated is not _UNSET:
                if raw_associated is not None and not isinstance(raw_associated, list):
                    return command_error(
                        'associated_algorithms 必须为数组：请传入关联算法列表', code=400)
                relations = extract_associated_relations(raw_associated or [])
                # 主维度更新显式携带空关联 → 400（前端守卫的服务端兜底）；
                # 显式清空只允许历史未定类型的数据（dimension_type 非 main）。
                target_type = data.get('dimension_type')
                if target_type is None:
                    target_type = getattr(dim, 'dimension_type', None)
                if target_type == DIMENSION_TYPE_MAIN and not relations:
                    from shared.utils.algorithm_association import required_algorithm_error
                    return command_error(required_algorithm_error(
                        'associated_algorithms', '更新主维度',
                        empty=True), code=400)
                from shared.utils.algorithm_association import validate_algorithm_type_exists
                for rel in relations:
                    algo_err = validate_algorithm_type_exists(
                        rel.get('algorithm_type'), 'associated_algorithms', '更新主维度')
                    if algo_err:
                        return command_error(algo_err, code=400)

            self._apply_dimension_fields(dim, data)

            if raw_associated is not _UNSET:
                self.repo.sync_relations(dim.id, relations)
                algo_type = get_default_algorithm_type(relations)
            else:
                # 未携带关联算法时按库内现有关系取默认算法；没有关联算法则
                # 不写映射，绝不回落到某个真实算法名（INT-2355）。
                algo_type = get_default_algorithm_type(
                    self.repo.list_relations_by_dimension(dim.id))

            err = self._sync_dimension_params(dim.id, data, algo_type, update_mode=True)
            if err:
                # INT-1691：dim 字段已就地修改（dirty），返回前必须回滚
                self.repo.rollback()
                return err

            self._sync_update_body_template(dim, data)

            dim.updated_at = now_cst()
            dim.updated_by_user_id = get_current_user_id()

            # 主维度继承 API 配置给子维度
            if dim.dimension_type == DIMENSION_TYPE_MAIN:
                self._inherit_fields_to_sub_dimensions(dim)

            self.repo.commit()
            self._refresh_stats_cache("更新评分维度")
            publish_dimension_config_changed('update', dim_id=dim_id)

            return command_ok('评分维度更新成功')
        except AlgorithmExistenceCheckError as e:
            self.repo.rollback()
            return command_error(str(e), code=503)
        except Exception as e:
            self.repo.rollback()
            logger.error(f"更新评分维度失败: {e}")
            return command_error(str(e))
        finally:
            end_read_transaction()

    def _sync_update_body_template(self, dim, data: Dict[str, Any]) -> None:
        """更新场景的 body_template 同步：以已解析的 required_inputs 为准。"""
        required_inputs = data.get('required_inputs')
        if required_inputs is not None and isinstance(required_inputs, list):
            updated_param_codes = self._extract_param_codes(required_inputs)
            if updated_param_codes:
                current_api_settings = dim.api_settings or {}
                dim.api_settings = self._sync_body_template(current_api_settings, updated_param_codes)


# 保持向后兼容的模块级别名（原文件导出）
_publish_dimension_config_changed = publish_dimension_config_changed
_DIMENSION_MODEL_FIELDS = DIMENSION_MODEL_FIELDS

# 模块级单例
evaluation_command_service = EvaluationCommandService()
