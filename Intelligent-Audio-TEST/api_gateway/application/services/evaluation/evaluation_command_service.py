"""评估维度写操作 Service（CQRS Command Side）。

按 DDD 原则，网关不再直接操作 DB，而是通过 gRPC 调用 evaluation_service。
保留 Pydantic schema 校验与文件导入/导出所需的本地 I/O 逻辑。
"""
import json
import io
import pandas as pd
from datetime import datetime

from shared.utils.status_constants import TaskStatus
from api_gateway.infrastructure.request_adapter import request
from fastapi.responses import Response
from api_gateway.utils.response import success_response, error_response
# 跨服务调用：通过 ACL 仓储调用各微服务
from api_gateway.infrastructure.acl import (
    EvaluationConfigAclRepositoryImpl,
    ReevaluationAclRepositoryImpl,
    TaskConfigAclRepositoryImpl,
)
from api_gateway.schemas.common import IdData
from api_gateway.schemas.evaluation import (
    CategoryCreateInput,
    CategoryUpdateInput,
    DimensionCreateInput,
    DimensionUpdateInput,
    DimensionImportResult,
    BatchActionInput,
    FileImportInput,
    TaskReevaluateInput,
    TaskReevaluateResult,
    ScoreCalculateInput,
    ScoreData,
    DimensionExportQuery,
)


def _parse_query_params(model_cls):
    params = {k: v[0] if isinstance(v, list) else v for k, v in request.args.to_dict().items()}
    return model_cls.model_validate(params)


# 评估维度导入：算法关联关系的默认权重。
# 口径说明：文件「权重」列是**维度自身权重**（Dimension.weight，参与评分汇总），
# 与算法-维度关联关系权重（AlgorithmDimensionRelation.weight）不是同一概念；
# 导入时「权重」写入维度自身字段，关联关系权重统一取默认 1.0（1b63be8a9 评审 P3）。
_IMPORT_ASSOCIATION_DEFAULT_WEIGHT = 1.0


def _parse_import_dimension_weight(row):
    """读取导入行「权重」列 → 维度自身权重（int）；缺失/非法返回 None（不覆盖现值）。"""
    if '权重' in row:
        raw = row.get('权重')
    elif 'weight' in row:
        raw = row.get('weight')
    else:
        return None
    if raw is None:
        return None
    try:
        if pd.isna(raw):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def _build_import_algorithm_association(algorithm_type, *, is_default=True):
    """构造算法关联关系项（关系权重固定默认 1.0，与维度权重解耦）。"""
    return {
        'algorithm_type': algorithm_type,
        'is_default': is_default,
        'weight': _IMPORT_ASSOCIATION_DEFAULT_WEIGHT,
    }


def _merge_import_associations(existing_relations, default_algorithm_type):
    """更新既有主维度时补齐关联算法：保留现有关系，仅在缺省算法缺失时追加。"""
    merged = []
    seen = set()
    has_default = False
    for rel in existing_relations or []:
        if not isinstance(rel, dict):
            continue
        algo_type = (rel.get('algorithm_type') or rel.get('algorithmType') or '')
        algo_type = algo_type.strip() if isinstance(algo_type, str) else ''
        if not algo_type or algo_type in seen:
            continue
        seen.add(algo_type)
        is_default = rel.get('is_default', rel.get('isDefault', False))
        has_default = has_default or bool(is_default)
        merged.append({
            'algorithm_type': algo_type,
            'is_default': bool(is_default),
            'weight': rel.get('weight', _IMPORT_ASSOCIATION_DEFAULT_WEIGHT),
        })
    if default_algorithm_type and default_algorithm_type not in seen:
        merged.append(_build_import_algorithm_association(
            default_algorithm_type, is_default=not has_default))
    return merged


def _row_str(row, keys, default=''):
    """安全读取 pandas 行中的字符串列：兼容中英文列名，None/NaN 视为缺失。"""
    for key in keys:
        if key not in row:
            continue
        value = row[key]
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except (TypeError, ValueError):
            pass
        return str(value).strip()
    return default


_evaluation_acl = EvaluationConfigAclRepositoryImpl()
_task_acl = TaskConfigAclRepositoryImpl()
_reevaluation_acl = ReevaluationAclRepositoryImpl()


def _eval_category_data(cat_id):
    """预取评估分类详情 data（含 visibility/created_by_user_id），供写路径审计旁路判定。"""
    try:
        raw = _evaluation_acl.list_categories().get('data') or {}
        items = raw.get('items', []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        for item in items:
            if str(item.get('id')) == str(cat_id):
                return item or {}
        return {}
    except Exception:
        return {}


# 文件导出取全量维度的分页大小（对齐旧库"导出全部"语义）
_EXPORT_ALL_PER_PAGE = 100000


class EvaluationCommandService:
    """评估维度写操作 Service（CQRS Command Side）。"""

    # --- 分类管理 (Category Management) ---

    @staticmethod
    def create_category():
        try:
            req = CategoryCreateInput.model_validate(request.get_json())
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        data = req.model_dump(by_alias=False, exclude_none=True)
        result = _evaluation_acl.create_category(data)

        if result.get('success'):
            return success_response(result.get('data'), result.get('message', '分类创建成功'), http_code=201)
        return error_response(result.get('message', '操作失败'), result.get('code', 400))

    @staticmethod
    def update_category(cat_id):
        try:
            req = CategoryUpdateInput.model_validate(request.get_json())
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        data = req.model_dump(by_alias=False, exclude_none=True)

        # INT-466：admin 修改私有评估分类落 PRIVATE_RESOURCE_ACCESS 审计（旁路预取，仅 admin 取数）
        from api_gateway.application.services.visibility.visibility_audit import (
            maybe_audit_private_write,
            preload_private_state,
        )
        pre_data = preload_private_state(lambda: _eval_category_data(cat_id))

        result = _evaluation_acl.update_category(cat_id, data)

        if result.get('success'):
            maybe_audit_private_write('category', cat_id, 'update', pre_data)
            return success_response(result.get('data'), result.get('message', '分类更新成功'))
        code = result.get('code', 400)
        if code == 404:
            return error_response("未找到分类", 404)
        return error_response(result.get('message', '操作失败'), code)

    @staticmethod
    def delete_category(cat_id):
        # INT-466：admin 删除私有评估分类落 PRIVATE_RESOURCE_ACCESS 审计（旁路预取，仅 admin 取数）
        from api_gateway.application.services.visibility.visibility_audit import (
            maybe_audit_private_write,
            preload_private_state,
        )
        pre_data = preload_private_state(lambda: _eval_category_data(cat_id))

        result = _evaluation_acl.delete_category(cat_id)

        if result.get('success'):
            maybe_audit_private_write('category', cat_id, 'delete', pre_data)
            return success_response(None, result.get('message', '分类已删除'))
        code = result.get('code', 400)
        if code == 404:
            return error_response("未找到分类", 404)
        return error_response(result.get('message', '操作失败'), code)

    # --- 维度管理 (Dimension Management) ---

    # 创建新的评分维度
    @staticmethod
    def create():
        data = request.get_json()
        try:
            validated = DimensionCreateInput.model_validate(data)
            data = validated.model_dump(exclude_none=True, by_alias=False)
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        # 处理评分规则（将字符串解析为字典并做结构校验）
        rule = data.get('rule')
        if rule and isinstance(rule, str):
            try:
                rule = json.loads(rule)
                data['rule'] = rule
            except json.JSONDecodeError:
                return error_response("规则格式错误: 无效的 JSON 字符串")
        if rule and isinstance(rule, dict):
            is_valid, msg = EvaluationCommandService.validate_rule_structure(rule)
            if not is_valid:
                return error_response(f"规则格式错误: {msg}")

        result = _evaluation_acl.create_dimension(data)

        if result.get('success'):
            return success_response(result.get('data'), result.get('message', '评分维度创建成功'), http_code=201)
        return error_response(result.get('message', '操作失败'), result.get('code', 400))

    # 更新评分维度信息
    @staticmethod
    def update(dim_id):
        data = request.get_json()
        try:
            validated = DimensionUpdateInput.model_validate(data)
            data = validated.model_dump(exclude_none=True, by_alias=False)
            # INT-1351：显式传入 category_id=null（未分类）时保留该键，透传 evaluation_service 清空分类；
            # 否则 exclude_none 丢弃后编辑设未分类不落库（对齐 INT-1334 标签同款修复）
            if 'category_id' in validated.model_fields_set:
                data['category_id'] = validated.category_id
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        # 处理评分规则（将字符串解析为字典并做结构校验）
        if 'rule' in data:
            rule = data['rule']
            if isinstance(rule, str):
                try:
                    rule = json.loads(rule)
                    data['rule'] = rule
                except json.JSONDecodeError:
                    return error_response("规则格式错误: 无效的 JSON 字符串")
            if rule and isinstance(rule, dict):
                is_valid, msg = EvaluationCommandService.validate_rule_structure(rule)
                if not is_valid:
                    return error_response(f"规则格式错误: {msg}")

        # INT-466：admin 修改私有维度落 PRIVATE_RESOURCE_ACCESS 审计（旁路预取，仅 admin 取数）
        from api_gateway.application.services.visibility.visibility_audit import (
            maybe_audit_private_write,
            preload_private_state,
        )
        pre_data = preload_private_state(
            lambda: _evaluation_acl.get_dimension(dim_id).get('data') or {})

        result = _evaluation_acl.update_dimension(dim_id, data)

        if result.get('success'):
            maybe_audit_private_write('dimension', dim_id, 'update', pre_data)
            return success_response(result.get('data'), result.get('message', '评分维度更新成功'))
        code = result.get('code', 400)
        if code == 404:
            return error_response("未找到评分维度", 404)
        return error_response(result.get('message', '操作失败'), code)

    @staticmethod
    def validate_rule_structure(rule):
        """验证评分规则的 JSON 结构"""
        if not isinstance(rule, dict):
            return False, "规则必须是一个 JSON 对象"

        if 'rules' not in rule:
            return False, "规则对象必须包含 'rules' 字段"

        rules_list = rule['rules']
        if not isinstance(rules_list, list):
            return False, "'rules' 字段必须是一个列表"

        valid_conditions = ['>', '>=', '<', '<=', '==', '!=']
        for idx, r in enumerate(rules_list):
            if not isinstance(r, dict):
                return False, f"第 {idx + 1} 条规则必须是一个对象"

            if 'condition' not in r or 'value' not in r or 'score' not in r:
                return False, f"第 {idx + 1} 条规则缺少必要字段 (condition, value, score)"

            if r['condition'] not in valid_conditions:
                return False, f"第 {idx + 1} 条规则的条件无效: {r['condition']}"

            if not isinstance(r['value'], (int, float)):
                return False, f"第 {idx + 1} 条规则的阈值必须是数字"

            if not isinstance(r['score'], (int, float)):
                return False, f"第 {idx + 1} 条规则的得分必须是数字"

        return True, "验证通过"

    # 计算分值（根据维度规则对输入值评分）
    @staticmethod
    def calculate_score(dim_id):
        try:
            req = ScoreCalculateInput.model_validate(request.get_json())
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        data = req.model_dump(by_alias=False, exclude_none=True)
        result = _evaluation_acl.calculate_score(dim_id, data)

        if result.get('success'):
            return success_response(result.get('data'), result.get('message', '分值计算完成'))
        code = result.get('code', 400)
        if code == 404:
            return error_response("维度不存在", 404)
        return error_response(result.get('message', '操作失败'), code)

    # 删除评分维度 (逻辑删除)
    @staticmethod
    def delete(dim_id):
        # INT-466：admin 删除私有维度落 PRIVATE_RESOURCE_ACCESS 审计（旁路预取，仅 admin 取数）
        from api_gateway.application.services.visibility.visibility_audit import (
            maybe_audit_private_write,
            preload_private_state,
        )
        pre_data = preload_private_state(
            lambda: _evaluation_acl.get_dimension(dim_id).get('data') or {})

        result = _evaluation_acl.delete_dimension(dim_id)

        if result.get('success'):
            maybe_audit_private_write('dimension', dim_id, 'delete', pre_data)
            return success_response(None, result.get('message', '评分维度已删除'))
        code = result.get('code', 400)
        if code == 404:
            return error_response("未找到评分维度", 404)
        return error_response(result.get('message', '操作失败'), code)

    # 批量操作
    @staticmethod
    def batch_action():
        try:
            req = BatchActionInput.model_validate(request.get_json())
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        data = req.model_dump(by_alias=False)
        result = _evaluation_acl.batch_action(data)

        if result.get('success'):
            return success_response(result.get('data'), result.get('message', '批量操作执行成功'))
        return error_response(result.get('message', '操作失败'), result.get('code', 400))

    # 批量调整维度排序（ids 顺序即新展示顺序，下标即 sort_order）
    @staticmethod
    def reorder():
        try:
            req = request.get_json() or {}
            ids = req.get('ids') or req.get('itemIds') or req.get('item_ids')
        except Exception:
            ids = None
        if not ids or not isinstance(ids, list):
            return error_response("缺少必要参数: ids (维度ID数组，顺序即新排序)")

        result = _evaluation_acl.batch_action({'action': 'reorder', 'ids': ids})

        if result.get('success'):
            return success_response(result.get('data'), result.get('message', '维度排序已更新'))
        return error_response(result.get('message', '操作失败'), result.get('code', 400))

    # 导出到文件
    @staticmethod
    def export_to_file():
        query = _parse_query_params(DimensionExportQuery)
        format_type = query.format.lower()
        ids = query.ids

        # 通过 gRPC 代理获取维度数据，避免直接访问 DB
        # （per_page 放大为全量：旧库导出为全量列表，分页默认值会截断）
        result = _evaluation_acl.list_dimensions(page=1, per_page=_EXPORT_ALL_PER_PAGE)
        if not result.get('success'):
            return error_response(result.get('message', '获取维度列表失败'))

        raw = result.get('data') or {}
        dimensions = raw.get('items', []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])

        if ids:
            id_list = [int(i) for i in ids.split(',')]
            dimensions = [d for d in dimensions if d.get('id') in id_list]

        # 所属主维度名称映射（对齐旧库：在同批维度集内解析父维度名）
        parent_name_map = {
            d.get('id'): d.get('name') for d in dimensions if d.get('id') is not None
        }

        data = []
        for d in dimensions:
            rule = d.get('rule')
            api_settings = d.get('api_settings') or d.get('apiSettings')
            dim_type = d.get('dimension_type') or ('sub' if d.get('parent_dimension_id') else 'main')
            parent_name = parent_name_map.get(d.get('parent_dimension_id'), '') if d.get('parent_dimension_id') else ''
            if format_type == 'excel':
                data.append({
                    "名称": d.get('name'),
                    "描述": d.get('description'),
                    "维度类型": "子" if dim_type == 'sub' else "主",
                    "所属主维度": parent_name,
                    "分类ID": d.get('category_id', d.get('categoryId')),
                    "类型": d.get('type'),
                    "Master入口URL": d.get('api_url', d.get('apiUrl')),
                    "结果类型": d.get('result_type', d.get('resultType')),
                    "权重": d.get('weight'),
                    "分数单位": d.get('score_unit', d.get('scoreUnit')),
                    "规则": json.dumps(rule, ensure_ascii=False) if rule is not None else '',
                    "API配置": json.dumps(api_settings, ensure_ascii=False) if api_settings is not None else '',
                    "状态": "启用" if d.get('status') else "禁用"
                })
            else:
                data.append({
                    "name": d.get('name'),
                    "description": d.get('description'),
                    "dimension_type": dim_type,
                    "parent_name": parent_name,
                    "category_id": d.get('category_id', d.get('categoryId')),
                    "type": d.get('type'),
                    "api_url": d.get('api_url', d.get('apiUrl')),
                    "result_type": d.get('result_type', d.get('resultType')),
                    "weight": d.get('weight'),
                    "score_unit": d.get('score_unit', d.get('scoreUnit')),
                    "rule": rule,
                    "api_settings": api_settings,
                    "status": d.get('status')
                })

        if format_type == 'excel':
            df = pd.DataFrame(data)
            output = io.BytesIO()
            with pd.ExcelWriter(output, engine='openpyxl') as writer:
                df.to_excel(writer, index=False, sheet_name='评估维度')
            output.seek(0)
            # 内存字节流下载用 Response（FileResponse 仅接受磁盘路径，
            # 传 BytesIO 会在 os.stat 阶段 500）
            return Response(
                content=output.getvalue(),
                media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                headers={"Content-Disposition": f"attachment; filename=evaluation_dimensions_{datetime.now().strftime('%Y%m%d%H%M%S')}.xlsx"}
            )
        else:
            # 默认导出 JSON
            return success_response(data)

    @staticmethod
    def _find_dimension_by_name(name):
        """按名称精确查找未删除维度（导入查重/父维度解析共用），未找到返回 None。"""
        search_result = _evaluation_acl.list_dimensions(search=name, page=1, per_page=50)
        if not search_result.get('success'):
            return None
        raw = search_result.get('data') or {}
        items = raw.get('items', []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        for item in items:
            if item.get('name') == name:
                return item
        return None

    @staticmethod
    def _resolve_import_parent(row):
        """根据导入行的「父维度ID/所属主维度」列解析父维度；解析不到返回 None。"""
        parent_id_raw = _row_str(row, ['父维度ID', 'parent_dimension_id', 'parentDimensionId'])
        if parent_id_raw:
            try:
                result = _evaluation_acl.get_dimension(int(parent_id_raw))
                if result.get('success'):
                    parent = result.get('data') or {}
                    if parent and not parent.get('deleted'):
                        return parent
            except (TypeError, ValueError):
                pass
        parent_name = _row_str(row, ['所属主维度', 'parent_name', 'parentName'])
        if parent_name:
            return EvaluationCommandService._find_dimension_by_name(parent_name)
        return None

    # 从文件导入
    @staticmethod
    def import_from_file():
        if 'file' not in request.files:
            return error_response("未上传文件")

        file = request.files['file']

        form_data = {}
        for key in request.form:
            form_data[key] = request.form.get(key)

        try:
            req = FileImportInput.model_validate(form_data)
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        update_existing = req.update_existing
        # 导入缺省策略（1b63be8a9 评审 P1/P3）：行级 algorithm_type 优先，
        # 行内缺失时回落请求级 default_algorithm_type；两者都缺才按行级错误 400。
        # 请求显式携带 default 时仍校验其存在性（不存在 → 请求级 400），
        # 行级显式值也单独校验存在性。
        from shared.utils.algorithm_association import (
            AlgorithmExistenceCheckError,
            normalize_algorithm_type,
            required_algorithm_error,
            validate_algorithm_type_exists,
        )
        default_algorithm_type = normalize_algorithm_type(req.default_algorithm_type)
        if default_algorithm_type:
            try:
                algo_err = validate_algorithm_type_exists(
                    default_algorithm_type, 'default_algorithm_type', '导入评估维度')
            except AlgorithmExistenceCheckError as e:
                return error_response(str(e), 503, http_code=503)
            if algo_err:
                return error_response(algo_err, 400)

        try:
            if file.filename.endswith('.xlsx') or file.filename.endswith('.xls'):
                # 上传包装器仅代理 read、不可 seek，pandas/openpyxl 需可 seek 缓冲
                df = pd.read_excel(io.BytesIO(file.read()))
            elif file.filename.endswith('.json'):
                df = pd.read_json(file)
            else:
                return error_response("不支持的文件格式，请使用 Excel 或 JSON")

            import_count = 0
            update_count = 0

            for row_idx, (_, row) in enumerate(df.iterrows(), start=1):
                name = row.get('名称') or row.get('name')
                if not name:
                    continue

                # 行级算法优先，缺省回落默认算法；两者都无 → 行级错误 400；
                # 显式行值也要校验存在性
                row_algorithm_type = normalize_algorithm_type(
                    _row_str(row, ['algorithm_type', 'algorithmType', '算法类型']))
                resolved_algorithm_type = row_algorithm_type or default_algorithm_type
                if not resolved_algorithm_type:
                    return error_response(
                        f'第{row_idx}行: '
                        + required_algorithm_error('algorithm_type', '导入评估维度')
                        + '（请在导入文件行内指定 algorithm_type，'
                        '或在请求中传 default_algorithm_type）',
                        400)
                if row_algorithm_type:
                    row_algo_err = validate_algorithm_type_exists(
                        row_algorithm_type, 'algorithm_type', '导入评估维度')
                    if row_algo_err:
                        return error_response(f'第{row_idx}行: {row_algo_err}', 400)
                dimension_weight = _parse_import_dimension_weight(row)

                # 主/子层级信息（导出的 Excel/JSON 文件均带这两列；旧文件无此列时按主维度处理）
                dim_type_raw = _row_str(row, ['维度类型', 'dimension_type', 'dimensionType']).lower()
                is_sub_type = dim_type_raw in ('sub', '子', '子维度')
                parent = EvaluationCommandService._resolve_import_parent(row)

                rule_str = row.get('规则') or row.get('rule', '{}')
                if isinstance(rule_str, str):
                    rule = json.loads(rule_str)
                else:
                    rule = rule_str

                api_settings_str = row.get('API配置') or row.get('api_settings') or row.get('api_settings', '{}')
                if isinstance(api_settings_str, str):
                    api_settings = json.loads(api_settings_str)
                else:
                    api_settings = api_settings_str

                api_url_value = row.get('API链接') or row.get('api_url') or row.get('api_url')
                api_endpoints = [{'url': api_url_value}] if api_url_value else []
                # 通过代理查找现有维度
                existing = EvaluationCommandService._find_dimension_by_name(name)
                existing_dim_id = existing.get('id') if existing else None

                if existing_dim_id and update_existing:
                    data = {
                        "name": name,
                        "description": row.get('描述') or row.get('description'),
                        "category_id": int(row.get('分类ID') or row.get('category_id') or row.get('category_id', 1)),
                        "type": row.get('类型') or row.get('type', '性能指标'),
                        "api_endpoints": api_endpoints,
                        "result_type": int(row.get('结果类型') or row.get('result_type') or row.get('result_type', 1)),
                        "score_unit": row.get('分数单位') or row.get('score_unit') or row.get('scoreUnit'),
                        "rule": rule,
                        "api_settings": api_settings,
                    }
                    # 维度自身权重（与算法关联关系权重解耦）
                    if dimension_weight is not None:
                        data["weight"] = dimension_weight
                    # 层级联动：文件带层级列时同步更新维度类型与父维度
                    if dim_type_raw:
                        data["dimension_type"] = 'sub' if is_sub_type else 'main'
                    if parent is not None:
                        data["parent_dimension_id"] = parent.get('id')
                    # 更新既有主维度时补齐关联算法（保留既有关系，缺省算法缺失则追加）
                    existing_dim_type = (
                        (existing or {}).get('dimension_type')
                        or ('sub' if (existing or {}).get('parent_dimension_id') else 'main'))
                    target_dim_type = data.get('dimension_type') or existing_dim_type
                    if target_dim_type == 'main':
                        existing_relations = (existing or {}).get('associated_algorithms')
                        if not existing_relations:
                            try:
                                detail = _evaluation_acl.get_dimension(existing_dim_id)
                                if detail.get('success'):
                                    existing_relations = (
                                        detail.get('data') or {}).get('associated_algorithms')
                            except Exception:
                                existing_relations = None
                        data["associated_algorithms"] = _merge_import_associations(
                            existing_relations, resolved_algorithm_type)
                    data = {k: v for k, v in data.items() if v is not None}
                    update_result = _evaluation_acl.update_dimension(existing_dim_id, data)
                    if update_result.get('success'):
                        update_count += 1
                elif not existing_dim_id:
                    data = {
                        "name": name,
                        "description": row.get('描述') or row.get('description'),
                        "category_id": int(row.get('分类ID') or row.get('category_id') or row.get('category_id',
                                                                                                   (parent or {}).get('category_id') or 1)),
                        "type": row.get('类型') or row.get('type', '性能指标'),
                        # 子维度 API 配置置空，由父维度继承（对齐旧库）
                        "api_endpoints": [] if parent is not None else api_endpoints,
                        "result_type": int(row.get('结果类型') or row.get('result_type') or row.get('result_type', 1)),
                        "score_unit": row.get('分数单位') or row.get('score_unit') or row.get('scoreUnit'),
                        "rule": rule,
                        "api_settings": {} if parent is not None else api_settings,
                        "status": True
                    }
                    # 维度自身权重（文件「权重」列，不再误当作算法关联权重）
                    if dimension_weight is not None:
                        data["weight"] = dimension_weight
                    if parent is not None:
                        # 子维度：挂到父维度（继承任务关键字），排序由服务端按父段编码
                        data["dimension_type"] = 'sub'
                        data["parent_dimension_id"] = parent.get('id')
                        data["task_type_code"] = (
                            _row_str(row, ['任务关键字', 'task_type_code', 'taskTypeCode'])
                            or parent.get('task_type_code') or '')
                    elif not is_sub_type or dim_type_raw:
                        # 显式「主」行 / 子标记但解析不到父维度的兜底：均按主维度落库
                        # （对齐旧库语义与 update 路径的层级同步）
                        data["dimension_type"] = 'main'
                    # 新建主维度关联算法：关系权重固定默认 1.0（不是维度权重）
                    if data.get('dimension_type') == 'main':
                        data["associated_algorithms"] = [
                            _build_import_algorithm_association(
                                resolved_algorithm_type, is_default=True)
                        ]
                    data = {k: v for k, v in data.items() if v is not None}
                    create_result = _evaluation_acl.create_dimension(data)
                    if create_result.get('success'):
                        import_count += 1

            return success_response(
                DimensionImportResult(imported=import_count, updated=update_count),
                f"导入成功: 新增 {import_count} 条, 更新 {update_count} 条",
            )

        except AlgorithmExistenceCheckError as e:
            return error_response(str(e), 503, http_code=503)
        except Exception as e:
            return error_response(f"导入失败: {str(e)}")

    @staticmethod
    def reevaluate_task_results():
        try:
            req = TaskReevaluateInput.model_validate(request.get_json())
        except Exception as e:
            return error_response(f"数据验证失败: {str(e)}")

        task_id = req.task_id
        reevaluate_type = req.reevaluate_type
        reextract_device_output = req.reextract_device_output

        # INT-302：按用例+按维度选择——仅显式携带时下发（缺省保持整任务语义）
        reeval_options = {}
        if req.mode:
            reeval_options['mode'] = req.mode
        if req.case_ids:
            reeval_options['case_ids'] = [str(c) for c in req.case_ids]
        if req.dimension_ids:
            reeval_options['dimension_ids'] = [int(d) for d in req.dimension_ids]
        # 按结果类型过滤（实时/非实时等）：仅显式携带非空集时下发，缺省全量
        if req.result_types:
            cleaned_result_types = [str(t).strip() for t in req.result_types if str(t).strip()]
            if cleaned_result_types:
                reeval_options['result_types'] = cleaned_result_types

        # 通过 task_config_service 获取任务信息（替代 get_db_session().get(Task, task_id)）
        task_result = _task_acl.get_task_detail(task_id)
        if not task_result.get('success'):
            return error_response("未找到任务", 404)

        task_data = task_result.get('data') or {}
        task_status = task_data.get('status')

        if task_status not in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.STOPPED, TaskStatus.PAUSED, TaskStatus.SKIPPED]:
            return error_response("只有已完成/失败/停止/暂停/跳过的任务才能重新评估")

        # 跨服务调用：通过 ACL 仓储重新评估
        reeval_result = _reevaluation_acl.submit(
            task_id=task_id,
            reextract_device_output=reextract_device_output,
            reevaluate_type=reevaluate_type,
            options=reeval_options or None,
        )
        success = reeval_result.success
        message = reeval_result.message

        if success:
            # 展示口径（对齐旧库"实际用例数"）：任务详情携带的用例总数即重新评估队列规模；
            # 按用例选择时以实际选中集合规模为准（INT-302）
            if reeval_options.get('case_ids'):
                queued_count = len(reeval_options['case_ids'])
            else:
                queued_count = int(task_data.get('total_cases') or 0)
            return success_response(
                TaskReevaluateResult(
                    total_cases=queued_count,
                    queued_cases=queued_count,
                    reextracted_cases=0,
                    message=message
                ),
                message
            )
        else:
            return error_response(message)
