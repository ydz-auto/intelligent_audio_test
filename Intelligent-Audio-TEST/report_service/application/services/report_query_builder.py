# -*- coding: utf-8 -*-
"""报告查询构建器（report_service 版本）。

从 api_gateway/application/services/report/report_query_builder.py 迁移而来，
保持 ReportQueryBuilder 类及 gRPC helper 函数原有逻辑不变，仅做以下调整：
- 移除 api_gateway 专属依赖（report_utils.metrics_mixin / report_compare_helpers /
  report_utils.resource_mixin），gRPC helper 统一从
  report_service.infrastructure.clients.grpc_clients 导入
- 移除未使用的 typing / query_utils 导入
"""

from typing import List, Optional

from shared.utils.number_utils import to_finite_float

from report_service.domain.services.aggregation_strategies import (
    dimension_value_range,
    is_valid_dimension_value,
)

# 复用 grpc_clients 中已定义的 gRPC helper，避免重复实现
from report_service.infrastructure.clients.grpc_clients import (
    _grpc_get_dimension_results_by_result_ids as _grpc_get_dim_results,
    _grpc_get_task_case_ids,
    _grpc_get_task_case_ids_batch,
    _grpc_get_test_results_by_task_and_case,
    _grpc_list_testcases_by_ids,
    _grpc_get_task_devices,
    _grpc_get_task_apis,
    _grpc_get_devices_by_ids,
    _grpc_get_apis_by_ids,
    _grpc_get_tags_by_category,
    _dim_id,
)


class ReportQueryBuilder:
    @staticmethod
    def build_test_case_query(
        task_id: int,
        category: Optional[str] = None,
        categories: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        include_untagged: bool = False
    ) -> tuple:
        """
        构建测试用例查询

        Returns:
            (test_cases, test_case_ids, task_cases)
        """
        # 通过 gRPC 获取 TaskCase 列表
        task_cases = _grpc_get_task_case_ids(task_id)
        test_case_ids = [tc.get('test_case_id') for tc in task_cases if tc.get('test_case_id')]

        # 通过 gRPC 批量获取 TestCase 详情
        tc_map = _grpc_list_testcases_by_ids(test_case_ids)
        test_cases = list(tc_map.values())

        # 客户端过滤 category / categories / tags
        if category and category != 'all':
            test_cases = [
                tc for tc in test_cases
                if _tc_group_name(tc) == category
            ]

        if categories and len(categories) > 0:
            cat_set = set(categories)
            test_cases = [
                tc for tc in test_cases
                if _tc_group_name(tc) in cat_set
            ]

        if include_untagged:
            if tags and len(tags) > 0:
                tag_set = set(tags)
                test_cases = [
                    tc for tc in test_cases
                    if _tc_has_any_tag(tc, tag_set) or not _tc_has_tags(tc)
                ]
            else:
                test_cases = [tc for tc in test_cases if not _tc_has_tags(tc)]
        elif tags and len(tags) > 0:
            tag_set = set(tags)
            test_cases = [tc for tc in test_cases if _tc_has_any_tag(tc, tag_set)]

        return test_cases, test_case_ids, task_cases

    @staticmethod
    def build_merged_task_test_case_query(
        source_task_ids: List[int],
        category: Optional[str] = None,
        categories: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        include_untagged: bool = False
    ) -> tuple:
        task_cases = _grpc_get_task_case_ids_batch(source_task_ids)
        test_case_ids = [tc.get('test_case_id') for tc in task_cases if tc.get('test_case_id')]

        tc_map = _grpc_list_testcases_by_ids(test_case_ids)
        test_cases = list(tc_map.values())

        if category and category != 'all':
            test_cases = [tc for tc in test_cases if _tc_group_name(tc) == category]

        if categories and len(categories) > 0:
            cat_set = set(categories)
            test_cases = [tc for tc in test_cases if _tc_group_name(tc) in cat_set]

        if include_untagged:
            if tags and len(tags) > 0:
                tag_set = set(tags)
                test_cases = [tc for tc in test_cases if _tc_has_any_tag(tc, tag_set) or not _tc_has_tags(tc)]
            else:
                test_cases = [tc for tc in test_cases if not _tc_has_tags(tc)]
        elif tags and len(tags) > 0:
            tag_set = set(tags)
            test_cases = [tc for tc in test_cases if _tc_has_any_tag(tc, tag_set)]

        return test_cases, test_case_ids, task_cases

    @staticmethod
    def get_test_results_batch(
        test_case_ids: List[int],
        task_ids: Optional[List[int]] = None
    ) -> List:
        if not test_case_ids:
            return []
        return _grpc_get_test_results_by_task_and_case(test_case_ids, task_ids)

    @staticmethod
    def get_dimension_results_batch(
        result_ids: List[int],
        dimensions: Optional[List] = None,
    ) -> tuple:
        """返回 (dim_results_map, dim_stats) 元组，保持与原接口兼容。

        dim_results_map: {result_id: [item_dict, ...]}
        dim_stats: {dimension_id: {name, total_dimension_value, count}}
        dimensions 传入维度配置后，dim_stats 只累计落在维度有效值范围内的值。
        """
        if not result_ids:
            return {}, {}
        dim_map = _grpc_get_dim_results(result_ids)
        dim_range_by_id = {
            _dim_id(d): dimension_value_range(d)
            for d in (dimensions or []) if _dim_id(d) is not None
        }
        # 构建 dim_stats
        dim_stats = {}
        for rid, items in dim_map.items():
            for it in items:
                if not isinstance(it, dict):
                    continue
                dim_id = it.get('dimension_id')
                dim_val = to_finite_float(it.get('dimension_value'))
                dim_name = it.get('dimension_name') or it.get('name')
                if dim_id is None or not is_valid_dimension_value(
                        dim_val, value_range=dim_range_by_id.get(dim_id)):
                    continue
                if dim_id not in dim_stats:
                    dim_stats[dim_id] = {
                        "name": dim_name,
                        "total_dimension_value": 0,
                        "count": 0
                    }
                dim_stats[dim_id]["total_dimension_value"] += dim_val
                dim_stats[dim_id]["count"] += 1
        return dim_map, dim_stats

    @staticmethod
    def get_task_devices_apis(task_id: int) -> tuple:
        # 通过 gRPC 获取 TaskDevice / TaskAPI
        task_devices = _grpc_get_task_devices(task_id)
        task_apis = _grpc_get_task_apis(task_id)

        device_ids = [td.get('device_id') for td in task_devices if td.get('device_id')]
        api_ids = [ta.get('api_id') for ta in task_apis if ta.get('api_id')]

        devices_map = _grpc_get_devices_by_ids(device_ids) if device_ids else {}
        apis_map = _grpc_get_apis_by_ids(api_ids) if api_ids else {}
        devices = list(devices_map.values())
        apis = list(apis_map.values())

        return devices, apis, task_devices, task_apis

    @staticmethod
    def get_result_types_batch(
        task_id: int,
        device_ids: List[int],
        api_ids: List[int]
    ) -> tuple:
        device_result_types = {}
        api_result_types = {}

        # 通过 gRPC 获取 TestResult
        results = _grpc_get_test_results_by_task_and_case([], task_ids=[task_id])

        if device_ids:
            dev_id_set = set(device_ids)
            device_results = [r for r in results if r.get('device_id') in dev_id_set]
            for result in device_results:
                if result.get('device_id') and result.get('result_data'):
                    import json
                    try:
                        rd = result.get('result_data')
                        if isinstance(rd, str) and rd.strip():
                            result_data = json.loads(rd)
                        elif isinstance(rd, dict):
                            result_data = rd
                        else:
                            result_data = {}
                        result_type = result_data.get('result_type', 'default') if isinstance(result_data, dict) else 'default'
                    except Exception:
                        result_type = 'default'
                    types = device_result_types.setdefault(result.get('device_id'), [])
                    if result_type and result_type not in types:
                        types.append(result_type)

        if api_ids:
            api_id_set = set(api_ids)
            api_results = [r for r in results if r.get('api_id') in api_id_set]
            for result in api_results:
                if result.get('api_id') and result.get('result_data'):
                    import json
                    try:
                        rd = result.get('result_data')
                        if isinstance(rd, str) and rd.strip():
                            result_data = json.loads(rd)
                        elif isinstance(rd, dict):
                            result_data = rd
                        else:
                            result_data = {}
                        result_type = result_data.get('result_type', 'default') if isinstance(result_data, dict) else 'default'
                    except Exception:
                        result_type = 'default'
                    types = api_result_types.setdefault(result.get('api_id'), [])
                    if result_type and result_type not in types:
                        types.append(result_type)

        return device_result_types, api_result_types

    @staticmethod
    def extract_case_categories_and_tags(test_cases: List) -> tuple:
        # INT-419：兼容 {id: dict} 映射入参（_grpc_list_testcases_by_ids 契约），
        # 归一为 dict 值列表再迭代，避免 str 键被当用例静默丢分组/标签
        if isinstance(test_cases, dict):
            test_cases = list(test_cases.values())
        case_categories_list = []
        case_tags_list = []
        seen_categories = set()
        seen_tags = set()
        seen_unresolved_tag_names = set()
        # 字符串 tag 按名解析用：name → {id, category_id, category_name}，惰性单次调用
        tag_name_to_meta = None

        for test_case in test_cases:
            group = _tc_get_group(test_case)
            if group:
                cat_id = group.get('id') if isinstance(group, dict) else getattr(group, 'id', None)
                cat_name = group.get('name') if isinstance(group, dict) else getattr(group, 'name', None)
                if cat_id is not None and cat_id not in seen_categories:
                    seen_categories.add(cat_id)
                    case_categories_list.append({
                        "id": cat_id,
                        "name": cat_name or "未命名分组"
                    })

            tc_tags = _tc_get_tags(test_case)
            for tag in tc_tags:
                if isinstance(tag, str):
                    # INT-2100 路线 A：真实 task_service 契约把用例 tags 序列化为
                    # 字符串名列表（testcase_query_service.py:123/:389），按名经
                    # GetTagsByCategory 单次调用解析分类；解析不到保持 category 为
                    # null、不丢标签（前端「未分类」兜底），与「task_service 交付
                    # tag dict」路线 B 前向兼容（契约变更后字符串路径自然退化兜底）。
                    if tag_name_to_meta is None:
                        tag_name_to_meta = _build_tag_name_meta_map()
                    meta = (tag_name_to_meta or {}).get(tag)
                    if meta:
                        tag_id = meta.get('id')
                        tag_name = meta.get('name') or tag
                        tag_category_id = meta.get('category_id')
                        tag_category_name = meta.get('category_name')
                    else:
                        tag_id = None
                        tag_name = tag
                        tag_category_id = None
                        tag_category_name = None
                else:
                    tag_id = tag.get('id') if isinstance(tag, dict) else getattr(tag, 'id', None)
                    tag_name = tag.get('name') if isinstance(tag, dict) else getattr(tag, 'name', None)
                    # INT-2100：透传标签分类。tag 对象（dict/ORM）里的 category_id /
                    # category_name 一并写入快照条目，供前端报告筛选 taxonomy 按分类展示；
                    # 无分类 tag 保持 null（前端「未分类」兜底）。字段与
                    # task_service tag_crud_service._tag_to_dict 对齐。
                    tag_category_id = (
                        tag.get('category_id') if isinstance(tag, dict)
                        else getattr(tag, 'category_id', None)
                    )
                    tag_category_name = (
                        tag.get('category_name') if isinstance(tag, dict)
                        else getattr(tag, 'category_name', None)
                    )
                if tag_id is not None:
                    if tag_id in seen_tags:
                        continue
                    seen_tags.add(tag_id)
                elif isinstance(tag, str):
                    # 解析不到 id 的字符串 tag：按名去重，仍输出不丢标签
                    # （前端「未分类」兜底展示；与路线 B 前向兼容）
                    if tag_name in seen_unresolved_tag_names:
                        continue
                    seen_unresolved_tag_names.add(tag_name)
                else:
                    # 非字符串且无 id 的 tag 保持既有行为跳过
                    # （真实契约 tags 只出现字符串名列表 / dict / ORM 对象两种形态）
                    continue
                case_tags_list.append({
                    "id": tag_id,
                    "name": tag_name or "未命名标签",
                    "category_id": tag_category_id,
                    "category_name": tag_category_name,
                })

        if not case_categories_list:
            case_categories_list.append({"id": "default_group", "name": "未分类"})

        if not case_tags_list:
            case_tags_list.append({
                "id": "default_tag",
                "name": "无标签",
                "category_id": None,
                "category_name": None,
            })

        return case_categories_list, case_tags_list

    @staticmethod
    def safe_keyword_filter(query, model_class, field_name: str, keyword: Optional[str]):
        """保留原签名，但在 gRPC 模式下不适用——返回原 query。"""
        if not keyword:
            return query
        # gRPC 模式下不支持 SQLAlchemy query 过滤，返回原样
        return query


# ---- TestCase dict/ORM 兼容辅助函数 ----

def _tc_group_name(tc):
    """获取 TestCase 的 group name。"""
    group = _tc_get_group(tc)
    if group is None:
        return None
    return group.get('name') if isinstance(group, dict) else getattr(group, 'name', None)


def _tc_get_group(tc):
    """从 TestCase（dict 或 ORM）读取 group。

    task_service ListTestCases 透传 group_name/group_id 顶层字段（无 group 对象），
    此处合成 {'id': group_id, 'name': group_name} 兜底（INT-1059 P2）。
    """
    if isinstance(tc, dict):
        g = tc.get('group')
        if g:
            return g
        if tc.get('group_name'):
            return {'id': tc.get('group_id'), 'name': tc.get('group_name')}
        return None
    g = getattr(tc, 'group', None)
    if g is not None:
        return g
    group_name = getattr(tc, 'group_name', None)
    if group_name:
        return {'id': getattr(tc, 'group_id', None), 'name': group_name}
    return None


def _tc_get_tags(tc):
    """从 TestCase（dict 或 ORM）读取 tags 列表。"""
    if isinstance(tc, dict):
        return tc.get('tags') or []
    return getattr(tc, 'tags', []) or []


def _tc_has_tags(tc):
    """判断 TestCase 是否有 tags。"""
    tags = _tc_get_tags(tc)
    return len(tags) > 0


def _tc_has_any_tag(tc, tag_set):
    """判断 TestCase 是否有任意一个 tag 在 tag_set 中。"""
    tags = _tc_get_tags(tc)
    for tag in tags:
        # gRPC 契约 tags 为字符串名列表（INT-2100 路线 A），兼容 dict/ORM tag 对象
        tag_name = tag if isinstance(tag, str) else (tag.get('name') if isinstance(tag, dict) else getattr(tag, 'name', None))
        if tag_name and tag_name in tag_set:
            return True
    return False


def _build_tag_name_meta_map():
    """单次调用 GetTagsByCategory，构建 tag 名 → {id, category_id, category_name} 映射。

    INT-2100 路线 A：task_service 契约把用例 tags 序列化为字符串名列表
    （testcase_query_service.py:123/:389），报告域按名解析分类。查询失败返回空
    dict —— 字符串 tag 全部走「解析不到」兜底：不丢标签、category_id/category_name
    为 null（前端「未分类」尾组兜底），与路线 B（task_service 交付 tag dict）前向兼容。
    """
    payload = _grpc_get_tags_by_category()
    if not isinstance(payload, dict):
        return {}
    meta_map = {}
    for group in payload.get('items') or []:
        if not isinstance(group, dict):
            continue
        for tag in group.get('tags') or []:
            if not isinstance(tag, dict):
                continue
            tag_name = tag.get('name')
            if not tag_name:
                continue
            meta_map[tag_name] = {
                'id': tag.get('id'),
                'name': tag_name,
                'category_id': tag.get('category_id'),
                'category_name': tag.get('category_name'),
            }
    return meta_map
