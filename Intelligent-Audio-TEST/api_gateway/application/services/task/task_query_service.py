import logging

from api_gateway.infrastructure.request_adapter import request
from api_gateway.utils.response import success_response, error_response
from api_gateway.utils.error_codes import ErrorCode
from api_gateway.infrastructure.acl import TaskConfigAclRepositoryImpl
from shared.utils.grpc_json import loads as _loads
from api_gateway.schemas.task import (
    TaskListData,
    TaskListItem,
    TaskDetailData,
    TaskProgressData,
    TaskProgressCurrentCase,
    TaskStatsData,
    TaskDomainStatsData,
    TaskDomainStatsQuery,
    TaskCaseBrief,
    TaskDeviceBrief,
    TaskApiBrief,
    TaskSourceBrief,
    TaskLabBrief,
    TaskLabsData,
    TaskReportItem,
    TaskReportsData,
    TaskListQuery,
)

logger = logging.getLogger(__name__)

_task_acl = TaskConfigAclRepositoryImpl()


def _parse_query_params(model_cls):
    params = {k: v[0] if isinstance(v, list) else v for k, v in request.args.to_dict().items()}
    return model_cls.model_validate(params)


class TaskQueryService:
    """任务查询读侧 Service（CQRS Query Side）。

    按 DDD 原则，网关不再直接操作 DB，而是通过 gRPC 调用 task_service。
    保留对路由层的签名不变（静态方法 + success_response/error_response 包装）。
    """

    # 获取所有任务，支持分页和过滤
    @staticmethod
    def get_all():
        raw_params = {k: v[0] if isinstance(v, list) else v
                      for k, v in request.args.to_dict().items()}
        # 多值查询参数（标签/被测设备/被测用例）：支持逗号分隔与重复参数
        getlist = getattr(request.args, 'getlist', lambda _key: [])
        for key in ('tags', 'device_ids', 'case_ids'):
            values = []
            for raw in getlist(key):
                values.extend([p.strip() for p in str(raw).split(',') if p.strip()])
            if values:
                raw_params[key] = list(dict.fromkeys(values))
            else:
                raw_params.pop(key, None)
        query = TaskListQuery.model_validate(raw_params)
        page = query.page
        per_page = query.per_page
        status = query.status
        algorithm_type = query.algorithm_type
        search = query.search
        start_date = query.start_date
        end_date = query.end_date
        # INT-141：收藏 / 回收站过滤
        favorite = query.favorite
        deleted = query.deleted
        # INT-301：评估状态过滤（与执行状态并列）
        evaluation_status = query.evaluation_status
        # INT-298：合并容器任务过滤（对齐 V9.7.10 合并页签数据源）
        merged = query.merged
        # INT-339：挑选合并容器任务过滤（挑选合并页签数据源）
        cherry_pick = query.cherry_pick
        # INT-577：合并方式快捷筛选（whole|picked）——映射为 merged/cherry_pick 布尔；
        # 与显式布尔并存时以 merge_type 为准
        merge_type = (query.merge_type or '').strip() or None
        if merge_type == 'whole':
            merged, cherry_pick = True, False
        elif merge_type == 'picked':
            merged, cherry_pick = False, True
        # INT-577：页签计数统计（merged=true ∪ cherry_pick=true 并集）
        stats = bool(query.stats)
        # INT-301 F1：执行状态过滤（复用派生口径，徽章与筛选一致）
        execution_status = query.execution_status
        # INT-466：可见性筛选（shared/private；空=全部）
        visibility = query.visibility
        tags = query.tags
        device_ids = query.device_ids
        case_ids = query.case_ids

        result = _task_acl.list_tasks(
            page=page,
            per_page=per_page,
            status=status,
            algorithm_type=algorithm_type,
            search=search,
            start_date=start_date,
            end_date=end_date,
            favorite=favorite,
            deleted=deleted,
            evaluation_status=evaluation_status,
            merged=merged,
            cherry_pick=cherry_pick,
            execution_status=execution_status,
            merge_type=merge_type,
            stats=stats,
            visibility=visibility,
            tags=tags,
            device_ids=device_ids,
            case_ids=case_ids,
        )

        if not result.get('success'):
            return error_response(result.get('message', '查询失败'))

        try:
            raw = result.get('data') or {}
            items = []
            for item in raw.get('items', []):
                report_info = item.get('reports', {})
                devices = [
                    TaskDeviceBrief(**d) for d in item.get('devices', [])
                ]
                apis = [
                    TaskApiBrief(**a) for a in item.get('apis', [])
                ]
                source_tasks = [
                    TaskSourceBrief(**st) for st in item.get('source_tasks', [])
                ]
                labs = [
                    TaskLabBrief(**l) for l in item.get('labs', [])
                ]
                items.append(
                    TaskListItem(
                        id=item.get('id'),
                        name=item.get('name'),
                        description=item.get('description'),
                        status=item.get('status'),
                        execution_status=item.get('execution_status'),
                        evaluation_status=item.get('evaluation_status'),
                        device_types=item.get('device_types', []),
                        config=item.get('config') if item.get('config') else {},
                        algorithm_type=item.get('algorithm_type'),
                        algorithm_params=item.get('algorithm_params') if item.get('algorithm_params') else None,
                        started_at=item.get('started_at'),
                        completed_at=item.get('completed_at'),
                        # 列表时间预估（read model 之后由应用服务补齐，此处透传）
                        expected_total_time=item.get('expected_total_time'),
                        expected_complete_time=item.get('expected_complete_time'),
                        total_cases=item.get('total_cases'),
                        case_count=item.get('total_cases'),
                        device_count=item.get('device_count', len(devices)),
                        completed_cases=item.get('completed_cases'),
                        failed_cases=item.get('failed_cases'),
                        # 列表进度：执行失败 / 评估失败按用例口径拆分
                        execution_failed_cases=item.get('execution_failed_cases'),
                        evaluation_failed_cases=item.get('evaluation_failed_cases'),
                        # 列表 hover 全量口径：执行中 / 评估中 / 排队中用例数
                        running_cases=item.get('running_cases'),
                        evaluating_cases=item.get('evaluating_cases'),
                        queued_cases=item.get('queued_cases'),
                        tags=item.get('tags', []),
                        created_at=item.get('created_at'),
                        updated_at=item.get('updated_at'),
                        # INT-141：收藏标记 / 回收站字段（read model 已计算，此处透传）
                        is_favorite=item.get('is_favorite'),
                        favorite_user_ids=item.get('favorite_user_ids', []),
                        # INT-339：挑选合并容器标记（read model 批量判定，此处透传）
                        is_cherry_pick=item.get('is_cherry_pick'),
                        # INT-577：合并方式 / 来源任务·结果计数（read model 计算，此处透传）
                        merge_type=item.get('merge_type'),
                        source_task_count=item.get('source_task_count'),
                        source_result_count=item.get('source_result_count'),
                        deleted=item.get('deleted'),
                        deleted_at=item.get('deleted_at'),
                        deleted_by_user_id=item.get('deleted_by_user_id'),
                        # INT-423/466：资源可见性与归属人（read model 透出，此处透传）
                        visibility=item.get('visibility'),
                        created_by_user_id=item.get('created_by_user_id'),
                        updated_by_user_id=item.get('updated_by_user_id'),
                        reports=TaskReportsData(
                            count=report_info.get('count', 0),
                            reports=[
                                TaskReportItem(
                                    id=r.get('id'),
                                    name=r.get('name'),
                                    status=r.get('status'),
                                    type=r.get('type'),
                                    created_at=r.get('created_at'),
                                )
                                for r in report_info.get('reports', [])
                            ],
                        ) if report_info else TaskReportsData(count=0, reports=[]),
                        devices=devices,
                        apis=apis,
                        source_tasks=source_tasks,
                        labs=labs,
                    )
                )

            return success_response(
                TaskListData(
                    items=items,
                    total=raw.get('total', 0),
                    page=raw.get('page', page),
                    per_page=raw.get('per_page', per_page),
                    pages=raw.get('pages', 0),
                    stats=raw.get('stats'),
                )
            )
        except Exception as e:
            # INT-755：历史数据/上游缺省字段触发嵌套模型校验失败时，列表裸 500 且
            # 无日志无法定位。此处捕获并打全栈，返回可读 500（定位具体字段）。
            logger.exception("任务列表响应构造失败: %s", e)
            return error_response(f"任务列表查询失败: {e}", code=500, http_code=500)

    # 获取单个任务详情
    @staticmethod
    def get_one(task_id):
        result = _task_acl.get_task_detail(task_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到任务", code=ErrorCode.NOT_FOUND, http_code=404)
            return error_response(result.get('message', '查询失败'))

        try:
            item = result.get('data') or {}
            # INT-466：admin 访问私有任务详情落 PRIVATE_RESOURCE_ACCESS 审计（旁路）
            from api_gateway.application.services.visibility.visibility_audit import (
                maybe_audit_private_detail,
            )
            maybe_audit_private_detail('task', task_id, item)
            cases = [
                TaskCaseBrief(
                    case_id=c.get('case_id'),
                    name=c.get('name'),
                    status=c.get('status'),
                    execution_status=c.get('execution_status'),
                    evaluation_status=c.get('evaluation_status'),
                    started_at=c.get('started_at'),
                    completed_at=c.get('completed_at'),
                    duration=c.get('duration'),
                    rounds_count=c.get('rounds_count'),
                    error_message=c.get('error_message'),
                    group_name=c.get('group_name'),
                    tags=c.get('tags', []),
                    evaluation_dimensions=c.get('evaluation_dimensions', []),
                    result_types=c.get('result_types') or [],
                    # INT-340：该用例下是否存在人工复核结果（read model 已计算，透传）
                    # INT-734：上游缺省/null 容错为 False（未复核）
                    # INT-755：历史任务上游可能缺省该键 → None，归一 False 保持 bool 契约
                    reviewed=bool(c.get('reviewed')),
                    # 用例级执行目标（一个用例 × 多 API/设备）：详情内逐目标对比
                    target_count=c.get('target_count'),
                    targets=c.get('targets') or [],
                )
                for c in item.get('cases', [])
            ]
            devices = [
                TaskDeviceBrief(**d) for d in item.get('devices', [])
            ]
            apis = [
                TaskApiBrief(**a) for a in item.get('apis', [])
            ]
            labs = [
                TaskLabBrief(**l) for l in item.get('labs', [])
            ]

            return success_response(
                TaskDetailData(
                    id=item.get('id'),
                    name=item.get('name'),
                    description=item.get('description'),
                    status=item.get('status'),
                    execution_status=item.get('execution_status'),
                    evaluation_status=item.get('evaluation_status'),
                    device_types=item.get('device_types', []),
                    config=item.get('config') if item.get('config') else {},
                    algorithm_type=item.get('algorithm_type'),
                    algorithm_params=item.get('algorithm_params') if item.get('algorithm_params') else None,
                    started_at=item.get('started_at'),
                    completed_at=item.get('completed_at'),
                    expected_total_time=item.get('expected_total_time'),
                    expected_complete_time=item.get('expected_complete_time'),
                    used_time=item.get('used_time'),
                    total_cases=item.get('total_cases'),
                    case_count=item.get('total_cases'),
                    device_count=len(devices),
                    completed_cases=item.get('completed_cases'),
                    failed_cases=item.get('failed_cases'),
                    # INT-340：任务下已复核结果条数（read model 已计算，透传——覆盖提醒/报告标记）
                    # INT-734：上游缺省/null 容错为 0（未复核）
                    # INT-755：历史任务上游可能缺省该键 → None，归一 0 保持 int 契约
                    review_count=item.get('review_count') or 0,
                    tags=item.get('tags', []),
                    cases=cases,
                    devices=devices,
                    apis=apis,
                    labs=labs,
                    created_at=item.get('created_at'),
                    updated_at=item.get('updated_at'),
                    # INT-423/466：资源可见性与归属人（read model 透出，此处透传）
                    visibility=item.get('visibility'),
                    created_by_user_id=item.get('created_by_user_id'),
                )
            )
        except Exception as e:
            # INT-755：历史数据/上游缺省字段触发校验失败时详情裸 500，无日志无法
            # 定位。此处捕获并打全栈，返回可读 500（定位具体字段/任务）。
            logger.exception("任务详情响应构造失败 task_id=%s: %s", task_id, e)
            return error_response(f"任务详情查询失败: {e}", code=500, http_code=500)

    # 获取任务关联实验室（INT-540：GET /api/tasks/{id}/labs，多实验室 N:M）
    @staticmethod
    def get_task_labs(task_id):
        from api_gateway.infrastructure.grpc_proxies.task_data_proxies import task_data_service

        try:
            data = task_data_service.get_task_labs(task_id)
        except Exception as e:
            logger.warning(f"获取任务实验室失败: {e}", exc_info=True)
            return error_response('获取任务实验室失败', 500)

        if data is None:
            return error_response("未找到任务", code=ErrorCode.NOT_FOUND, http_code=404)
        labs = [TaskLabBrief(**l) for l in data.get('labs', [])]
        return success_response(TaskLabsData(task_id=data.get('task_id', task_id), labs=labs))

    # 获取单个用例的执行详情
    @staticmethod
    def get_case_detail(task_id, case_id):
        result = _task_acl.get_case_detail(task_id, case_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到该任务关联的用例", code=ErrorCode.NOT_FOUND, http_code=404)
            return error_response(result.get('message', '查询失败'))

        data = result.get('data') or {}

        # 网关侧补充构建 reference_params + audios_list（通过 gRPC 调用 report_service）
        reference_params = data.get('reference_params', {})
        audios_list = data.get('audio_list', [])
        try:
            from api_gateway.infrastructure.grpc_proxies import report_config_service
            from shared.proto import report_service_pb2 as report_pb
            from api_gateway.infrastructure.acl import TestCaseConfigAclRepositoryImpl
            from shared.utils.grpc_json import dumps as _dumps

            _testcase_acl = TestCaseConfigAclRepositoryImpl()
            tc_res = _testcase_acl.get_testcase_detail(case_id)
            if tc_res.get('success'):
                case_info_dict = tc_res.get('data') or {}
                if case_info_dict:
                    stub = report_config_service.stub
                    resp = stub.BuildReferenceParams(report_pb.BuildReferenceParamsRequest(
                        data=_dumps({
                            'case_info': case_info_dict,
                            'case_results': data.get('_raw_results', []),
                        })
                    ))
                    if resp.success:
                        payload = _loads(resp.data, {}) or {}
                        if payload.get('reference_params'):
                            reference_params = payload['reference_params']
                        if payload.get('audios_list'):
                            audios_list = payload['audios_list']
        except Exception as e:
            logger.warning(f"构建 reference_params/audios_list 失败: {e}")

        response_data = {
            "task_id": data.get('task_id', task_id),
            "case_id": data.get('case_id', case_id),
            "case_name": data.get('case_name', '未知用例'),
            "status": data.get('status'),
            "execution_status": data.get('execution_status'),
            "evaluation_status": data.get('evaluation_status'),
            "started_at": data.get('started_at'),
            "completed_at": data.get('completed_at'),
            "duration": data.get('duration'),
            "error_message": data.get('error_message'),
            "audio_list": audios_list,
            "reference_params": reference_params,
            "algorithm_results": data.get('algorithm_results', []),
            "algorithm_type": data.get('algorithm_type', ''),
            "devices": data.get('devices', []),
            "metric_configs": data.get('metric_configs', []),
            "field_mapping": data.get('field_mapping', {'result': [], 'reference': []}),
            "result_audios": data.get('result_audios', {}),
            # 用例级执行目标（API/设备）：详情内逐目标对比（多目标时状态按用例聚合）
            "targets": data.get('targets', []),
        }

        return success_response(response_data)

    # 获取单个用例的执行结果
    @staticmethod
    def get_case_results(task_id, case_id):
        result = _task_acl.get_case_results(task_id, case_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到该任务关联的用例", code=ErrorCode.NOT_FOUND, http_code=404)
            return error_response(result.get('message', '查询失败'))

        return success_response(result.get('data'))

    # 获取任务实时进度
    @staticmethod
    def get_progress(task_id):
        result = _task_acl.get_task_progress(task_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到任务", code=ErrorCode.NOT_FOUND, http_code=404)
            return error_response(result.get('message', '查询失败'))

        item = result.get('data') or {}
        current_case_data = None
        cc = item.get('current_case')
        if cc:
            current_case_data = TaskProgressCurrentCase(
                case_id=cc.get('case_id'),
                name=cc.get('name'),
                step=cc.get('step', 'running'),
                started_at=cc.get('started_at'),
            )

        return success_response(
            TaskProgressData(
                task_id=str(item.get('task_id', task_id)),
                status=item.get('status'),
                execution_status=item.get('execution_status'),
                evaluation_status=item.get('evaluation_status'),
                total_cases=item.get('total_cases'),
                completed_cases=item.get('completed_cases'),
                failed_cases=item.get('failed_cases'),
                progress=item.get('progress', 0),
                current_case=current_case_data,
                updated_at=item.get('updated_at'),
            )
        )

    # 获取任务统计信息
    @staticmethod
    def stats(task_id):
        result = _task_acl.get_task_stats(task_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到任务", code=ErrorCode.NOT_FOUND, http_code=404)
            return error_response(result.get('message', '查询失败'))

        return success_response(TaskStatsData(**(result.get('data') or {})))

    # 任务域全量聚合统计（INT-200）：统计卡与图表数据源，与列表筛选/分页无关；
    # 任一聚合 RPC 失败即整体 400，不以 0 兜底（对齐 stats_cache INT-204 降级语义）
    @staticmethod
    def domain_stats():
        query = _parse_query_params(TaskDomainStatsQuery)
        granularity = query.granularity

        from api_gateway.infrastructure.grpc_proxies import task_data_service
        try:
            status_grouped = task_data_service.get_task_stats(group_by='status')
            trend_grouped = task_data_service.get_task_stats(
                group_by='trend', granularity=granularity)
            deleted_total = task_data_service.get_task_stats(deleted=True)
        except Exception as e:
            logger.exception('任务域聚合统计失败')
            return error_response(f'任务聚合统计失败: {e}')

        def _counts(grouped):
            return {
                str(item.get('key', '')): int(item.get('count', 0))
                for item in (grouped.get('items') or [])
            }

        status_counts = _counts(status_grouped)
        return success_response(TaskDomainStatsData(
            total=sum(status_counts.values()),
            deleted_total=int(deleted_total.get('total', 0)),
            status_counts=status_counts,
            trend=[
                {'key': str(item.get('key', '')), 'count': int(item.get('count', 0))}
                for item in (trend_grouped.get('items') or [])
            ],
            granularity=granularity,
        ))
