"""测试用例查询读侧 Service（CQRS Query Side）。

按 DDD 原则，网关不再直接操作 DB，而是通过 gRPC 调用 task_service。
保留对路由层的签名不变（静态方法 + success_response/error_response 包装）。
"""
import logging

from pydantic import ValidationError

from api_gateway.infrastructure.request_adapter import request
from api_gateway.utils.response import success_response, error_response
from api_gateway.utils.error_codes import ErrorCode
from shared.utils.status_constants import TaskStatus
from api_gateway.infrastructure.acl import (
    AudioAclRepositoryImpl,
    PlaybackAclRepositoryImpl,
    TaskConfigAclRepositoryImpl,
    TestCaseConfigAclRepositoryImpl,
)
from api_gateway.schemas.testcase import (
    TagListData,
    TestCaseAudioConfigItem,
    TestCaseDetailData,
    TestCaseDimensionBrief,
    TestCaseListItem,
    TestCaseListData,
    TestCaseListQuery,
    TestCasePreviewData,
    TestCaseStatsData,
)
from shared.utils import testcase_helpers as common

logger = logging.getLogger(__name__)

_testcase_acl = TestCaseConfigAclRepositoryImpl()
_audio_acl = AudioAclRepositoryImpl()
_task_acl = TaskConfigAclRepositoryImpl()
_playback_acl = PlaybackAclRepositoryImpl()


def _parse_query_params(model_cls):
    """从 request.args 提取查询参数并通过 APIModel 校验"""
    params = {k: v[0] if isinstance(v, list) else v for k, v in request.args.to_dict().items()}
    return model_cls.model_validate(params)


class TestCaseQueryService:
    """测试用例查询读侧 Service（CQRS Query Side）。

    网关侧只做参数提取 + gRPC 调用 + Pydantic 包装，不直接操作 DB。
    """

    @staticmethod
    def get_all():
        # INT-228：schema 校验失败（如 page=0）转 422 结构化错误，不再 500
        try:
            query = _parse_query_params(TestCaseListQuery)
        except ValidationError as e:
            return error_response(
                f"参数验证失败: {e}", code=ErrorCode.INVALID_PARAMS, http_code=422)
        page = query.page
        per_page = query.per_page
        keyword = query.keyword
        tag_name = query.tag
        group_id = query.group_id
        algorithm_type = query.algorithm_type
        view = query.view
        include_deleted = query.include_deleted
        # INT-141：收藏 / 回收站过滤
        favorite = getattr(query, 'favorite', False)
        only_deleted = getattr(query, 'only_deleted', False)
        # INT-193：评估维度过滤，下推 task_service 查询
        dimension_id = query.dimension_id
        # INT-539：按实验室过滤（含通用用例；下推 task_service lab_ids 过滤）
        lab_id = query.lab_id
        # INT-466：可见性筛选（shared/private；空=全部）
        visibility = getattr(query, 'visibility', None)

        result = _testcase_acl.list_testcases(
            page=page,
            per_page=per_page,
            keyword=keyword,
            tag=tag_name,
            group_id=group_id,
            algorithm_type=algorithm_type,
            view=view,
            include_deleted=include_deleted,
            dimension_id=dimension_id,
            favorite=favorite,
            only_deleted=only_deleted,
            lab_ids=[lab_id] if lab_id is not None else None,
            visibility=visibility,
        )

        if not result.get('success'):
            return error_response(result.get('message', '查询失败'))

        raw = result.get('data') or {}

        # 标签视图：按标签聚合返回
        if view == 'tag':
            # raw 结构: {items: [{tag, testCases: [...]}], total, page, per_page, pages}
            return success_response(raw)

        # 普通列表视图
        items = []
        for item in raw.get('items', []):
            items.append(
                TestCaseListItem(
                    id=item.get('id'),
                    name=item.get('name'),
                    description=item.get('description'),
                    group_id=item.get('group_id'),
                    group_name=item.get('group_name'),
                    tags=item.get('tags', []),
                    config=item.get('config') or {},
                    algorithm_params=item.get('algorithm_params'),
                    reference_params=item.get('reference_params'),
                    algorithm_type=item.get('algorithm_type'),
                    # INT-590：评估策略引用
                    strategy_id=item.get('strategy_id'),
                    strategy_overrides=item.get('strategy_overrides'),
                    created_at=item.get('created_at'),
                    updated_at=item.get('updated_at'),
                    is_favorite=item.get('is_favorite'),
                    deleted=item.get('deleted'),
                    deleted_at=item.get('deleted_at'),
                    deleted_by_user_id=item.get('deleted_by_user_id'),
                    total_duration=item.get('total_duration'),
                    # INT-423/466：资源可见性与归属人（read model 透出，此处透传）
                    visibility=item.get('visibility'),
                    created_by_user_id=item.get('created_by_user_id'),
                    # INT-539：lab 归属透出（config JSONB 解析，task_service 返回）
                    lab_id=item.get('lab_id'),
                    lab_name=item.get('lab_name'),
                    current_revision_no=item.get('current_revision_no'),
                    current_version_id=item.get('current_version_id'),
                    current_version_name=item.get('current_version_name'),
                    has_unversioned_changes=item.get('has_unversioned_changes'),
                )
            )

        return success_response(
            TestCaseListData(
                items=items,
                total=raw.get('total', 0),
                page=raw.get('page', page),
                per_page=raw.get('per_page', per_page),
                pages=raw.get('pages', 0),
            )
        )

    @staticmethod
    def get_one(tc_id):
        result = _testcase_acl.get_testcase_detail(tc_id)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                # INT-566 P1-5：私有非 owner/不存在详情按 404 映射（防探测口径统一）
                return error_response("未找到测试用例", code=404, http_code=404)
            return error_response(result.get('message', '查询失败'))

        item = result.get('data') or {}

        # INT-466：admin 访问私有用例详情落 PRIVATE_RESOURCE_ACCESS 审计（旁路）
        from api_gateway.application.services.visibility.visibility_audit import (
            maybe_audit_private_detail,
        )
        maybe_audit_private_detail('testcase', tc_id, item)

        # 构建 Pydantic 模型返回
        audios = [
            TestCaseAudioConfigItem(
                id=a.get('id'),
                audio_id=a.get('audio_id'),
                audio_name=a.get('audio_name'),
                spl=a.get('spl'),
                playback_device_id=common.normalize_optional_int(a.get('playback_device_id')),
                play_order=a.get('play_order'),
            )
            for a in item.get('audios', [])
        ]

        dimensions = [
            TestCaseDimensionBrief(
                id=d.get('id'),
                name=d.get('name'),
                type=d.get('type'),
            )
            for d in item.get('dimensions', [])
        ]

        return success_response(
            TestCaseDetailData(
                id=item.get('id'),
                name=item.get('name'),
                description=item.get('description'),
                group_id=item.get('group_id'),
                group_name=item.get('group_name'),
                group=item.get('group'),
                config=item.get('config') or {},
                algorithm_params=item.get('algorithm_params'),
                reference_params=item.get('reference_params'),
                algorithm_type=item.get('algorithm_type'),
                tags=item.get('tags', []),
                audios=audios,
                dimensions=dimensions,
                strategy_id=item.get('strategy_id'),
                strategy_overrides=item.get('strategy_overrides'),
                created_at=item.get('created_at'),
                updated_at=item.get('updated_at'),
                total_duration=item.get('total_duration'),
                # INT-423/466：资源可见性与归属人（read model 透出，此处透传）
                visibility=item.get('visibility'),
                created_by_user_id=item.get('created_by_user_id'),
                current_revision_no=item.get('current_revision_no'),
                current_version_id=item.get('current_version_id'),
                current_version_name=item.get('current_version_name'),
                has_unversioned_changes=item.get('has_unversioned_changes'),
            )
        )

    @staticmethod
    def preview(tc_id):
        """预览测试用例：支持前端播放和后端播放两种模式

        - frontend: 返回音频流URL，由前端浏览器播放
        - backend: 通过后端扬声器播放

        保留在网关侧：涉及跨服务编排（audio_service, playback_orchestrator），非纯 DB 操作。
        """
        # 通过 ACL 获取测试用例数据
        from api_gateway.schemas.testcase import TestCasePreviewRequest

        result = _testcase_acl.get_testcase_detail(tc_id)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                # INT-566 P1-5：私有非 owner/不存在详情按 404 映射（防探测口径统一）
                return error_response("未找到测试用例", code=404, http_code=404)
            return error_response(result.get('message', '查询失败'))

        tc = result.get('data') or {}
        if not tc:
            return error_response("未找到测试用例", 404)

        req_data = TestCasePreviewRequest.model_validate(request.get_json() or {})

        offset = req_data.offset
        preview_type = req_data.preview_type
        playback_mode = req_data.playback_mode or 'backend'

        config = tc.get('config') or {}

        # 注入 algorithm_params 到 config
        # 优先从独立列读，兼容旧数据从 config 读
        algorithm_params = tc.get('algorithm_params')
        algorithm_params_dict = common.get_algorithm_params_dict_for_columns(algorithm_params, 1) if algorithm_params else None
        if not algorithm_params_dict:
            algorithm_params_dict = common.get_algorithm_params_dict_for_executor(config)
        if algorithm_params_dict:
            config = config.copy() if config else {}
            config['algorithm_params'] = algorithm_params_dict

        # 从 rounds 获取音频
        audios_config = common.collect_audios(config)

        # 1. 检查音频配置
        if not audios_config:
            return error_response("用例未配置任何音频资源，无法预览")

        # 用例纯数据（差异#2 收尾）：直接使用全部音频
        preview_audios = audios_config

        if not preview_audios:
            return error_response("用例未配置有效的音频资源")

        # 获取所有有效音频的ID（多轮可能有多个音频）
        audio_ids = []
        seen_ids = set()
        for audio_config in preview_audios:
            audio_id = audio_config.get('audio_id') or audio_config.get('audioId')
            if audio_id and audio_id not in seen_ids:
                audio_ids.append(audio_id)
                seen_ids.add(audio_id)

        if not audio_ids:
            return error_response("用例未配置有效的音频ID")

        first_audio_id = audio_ids[0]

        # 计算总时长（所有音频时长之和）
        from api_gateway.infrastructure.grpc_proxies import algorithm_query_service as _algo_svc
        _overlap_params = _algo_svc.normalize_algorithm_params(config.get('algorithm_params', {})) if config else {}
        try:
            overlap_time = max(0.0, float(_overlap_params.get('overlap_time', 0))) if config else 0
        except (ValueError, TypeError):
            overlap_time = 0
        try:
            overlap_rate = max(0.0, min(1.0, float(_overlap_params.get('overlap_rate', 0)))) if config else 0
        except (ValueError, TypeError):
            overlap_rate = 0

        total_duration = 0
        # INT-564 宿主优先只读豁免：用例预览为宿主端点，音频元数据改走批量
        # permissive 读通道（by-ids），「能见宿主即可见其引用音频」，不被私有
        # 音频（非本 owner）的严格详情 404 阻断。
        _audio_by_id = {}
        try:
            _ids = [int(a) if str(a).isdigit() else a for a in audio_ids]
            _batch = _audio_acl.get_by_ids({'ids': _ids})
            if _batch.get('success'):
                for _rec in (_batch.get('data') or []):
                    if isinstance(_rec, dict) and _rec.get('id') is not None:
                        _audio_by_id[_rec['id']] = _rec
        except Exception:
            logger.warning("预览用例 %s 批量获取音频信息失败", tc_id, exc_info=True)
        for aid in audio_ids:
            _key = int(aid) if str(aid).isdigit() else aid
            rec = _audio_by_id.get(_key) or {}
            if rec.get('duration'):
                total_duration += rec.get('duration')

        # 前端播放模式：返回播放 URL（预签名直连桶 / 网关代理，见 AUDIO_STREAM_VIA_GATEWAY）
        if playback_mode == 'frontend':
            from shared.infrastructure.config import BaseConfig
            from shared.infrastructure.storage import storage

            # 生成播放 URL 的辅助函数（兼容旧数据裸 OSS key）
            def _make_presigned_url(file_path):
                # 网关代理模式：经服务器取流（服务器出流量），不返回预签名直连桶
                if BaseConfig.AUDIO_STREAM_VIA_GATEWAY:
                    return storage.build_download_url(file_path)
                path = file_path if file_path.startswith(('oss://', 'local://')) else storage.build_path('audios', file_path)
                url = storage.get_url(path, expires=3600)
                # 本地降级模式回退：网关 /audios/download 字节流路由（INT-146 缺陷4）
                return url or storage.build_download_url(file_path)

            audio_stream_urls = []
            for aid in audio_ids:
                _key = int(aid) if str(aid).isdigit() else aid
                rec = _audio_by_id.get(_key) or {}
                file_path = rec.get('file_path')
                if file_path:
                    audio_stream_urls.append(_make_presigned_url(file_path))

            if not audio_stream_urls:
                return error_response("音频文件不存在", 404)

            # 兼容：单个音频时也填 audio_stream_url
            audio_stream_url = audio_stream_urls[0] if audio_stream_urls else None

            return success_response(
                TestCasePreviewData(
                    test_case_id=tc_id,
                    preview_task_id=None,
                    status="frontend_preview_ready",
                    message="前端播放模式，返回音频流URL",
                    duration=total_duration,
                    playback_mode='frontend',
                    audio_id=first_audio_id,
                    audio_stream_url=audio_stream_url,
                    audio_stream_urls=audio_stream_urls if len(audio_stream_urls) > 1 else None,
                )
            )

        # 后端播放模式：检查E2E任务并执行播放
        # 通过 gRPC 检查是否有运行中的含物理设备用例任务（差异#2 收尾：
        # device_type='physical' 经 proto ListTasksRequest.type 字段承载）
        def _has_running_e2e_tasks():
            for st in (TaskStatus.QUEUED, TaskStatus.PENDING, TaskStatus.RUNNING):
                try:
                    r = _task_acl.list_tasks(page=1, per_page=1, status=st, device_type='physical')
                    if r.get('success'):
                        raw = r.get('data') or {}
                        if raw.get('total', 0) > 0:
                            return True
                except Exception:
                    continue
            return False

        if _has_running_e2e_tasks():
            return error_response("当前有待执行的E2E测试任务，不允许使用后端扬声器播放", 403)

        # 用例只关联逻辑音箱：实验室播放必须先选实验室，再解析成该实验室的实体播放设备
        lab_id = req_data.lab_id
        if lab_id is None:
            return error_response("实验室播放请先选择实验室")
        resolve_error = TestCaseQueryService._resolve_preview_speaker_groups(
            preview_audios, config, int(lab_id))
        if resolve_error:
            return error_response(resolve_error)

        # 通过 ACL 调用音频引擎
        preview_task_id = f"PREVIEW_{tc_id}"

        # 停止之前的预览
        _audio_acl.stop_task_audio_by_pattern("PREVIEW_")

        # 清除设备缓存，强制重新扫描
        _audio_acl.clear_device_cache()

        import time
        time.sleep(0.2)

        # 初始化预览停止标志（共享于 common 模块）
        common.preview_stop_flags[tc_id] = False

        try:
            # 通过 ACL 调用播放编排
            preview_result = _playback_acl.preview(
                audio_configs=preview_audios,
                case_config=config,
                task_id=preview_task_id,
                offset=offset,
                overlap_rate=overlap_rate,
                overlap_time=overlap_time,
                testcase_id=tc_id,
                testcase_name=tc.get('name'),
            )
            if not preview_result or not preview_result.result_data:
                return error_response("用例未配置有效的干声音频")

            total_duration = preview_result.result_data.get('total_duration', 0)
            common.log(
                'info',
                f"Previewing test case {tc_id}: offset={offset}, duration={total_duration:.2f}s",
                test_case_id=tc_id,
                category='preview',
            )

            return success_response(
                TestCasePreviewData(
                    test_case_id=tc_id,
                    preview_task_id=preview_task_id,
                    status="preview_started",
                    message="已启动用例预览放音",
                    duration=total_duration,
                    playback_mode='backend',
                    audio_id=first_audio_id,
                    audio_stream_url=None,
                )
            )
        except Exception as e:
            return error_response(f"预览失败: {str(e)}")

    @staticmethod
    def _resolve_preview_speaker_groups(audio_configs, case_config, lab_id):
        """逻辑音箱 → 该实验室实体播放设备（就地写入 playback_device_id / device_ids）

        Returns:
            None 成功；否则返回中文错误信息（逻辑音箱未配置该实验室设备）
        """
        from api_gateway.infrastructure.acl import PlaybackConfigAclRepositoryImpl

        if not isinstance(case_config, dict):
            case_config = {}
        acl = PlaybackConfigAclRepositoryImpl()
        cache = {}

        def _resolve(group_id):
            key = int(group_id)
            if key not in cache:
                result = acl.resolve_speaker_group_device(key, lab_id)
                data = result.data if result.success else None
                cache[key] = data.get('target_device_id') if isinstance(data, dict) else None
            return cache[key]

        targets = list(audio_configs or [])
        global_noise = case_config.get('background_noise')
        if isinstance(global_noise, dict):
            targets.append(global_noise)

        for cfg in targets:
            if not isinstance(cfg, dict):
                continue
            group_id = cfg.get('playback_speaker_group_id')
            if group_id not in (None, ''):
                target = _resolve(group_id)
                if target is None:
                    return f"逻辑音箱 {group_id} 未配置实验室 {lab_id} 的播放设备"
                cfg['playback_device_id'] = target
            group_ids = cfg.get('playback_speaker_group_ids')
            if isinstance(group_ids, list) and group_ids:
                device_ids = []
                for raw in group_ids:
                    target = _resolve(raw)
                    if target is None:
                        return f"逻辑音箱 {raw} 未配置实验室 {lab_id} 的播放设备"
                    device_ids.append(target)
                cfg['device_ids'] = device_ids
            nested = cfg.get('background_noise')
            if isinstance(nested, dict) and nested is not cfg:
                # 段级背景噪声也走同一解析（audio_configs 项内嵌）
                err = TestCaseQueryService._resolve_preview_speaker_groups(
                    [nested], {}, lab_id)
                if err:
                    return err
        return None

    @staticmethod
    def get_stats():
        result = _testcase_acl.get_testcase_stats()

        if not result.get('success'):
            return error_response(result.get('message', '查询失败'))

        data = result.get('data') or {}
        return success_response(TestCaseStatsData(**data))

    @staticmethod
    def get_tags():
        result = _testcase_acl.get_testcase_tags()

        if not result.get('success'):
            return error_response(result.get('message', '查询失败'))

        data = result.get('data') or {}
        tag_names = data.get('items', [])
        # INT-297：分页信封统一为 {items, page, pages, per_page, total}
        return success_response(TagListData(
            items=tag_names,
            total=data.get('total', len(tag_names)),
            page=data.get('page', 1),
            per_page=data.get('per_page', len(tag_names) or 1),
            pages=data.get('pages', 1),
        ))

    @staticmethod
    def get_ref_params(tc_id, round_number):
        """获取指定用例指定轮的参考参数文件内容"""
        result = _testcase_acl.get_testcase_ref_params(tc_id, round_number)

        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                # INT-1645：HTTP 状态与 body code 对齐（原实现 body 404 / HTTP 400）
                return error_response(result.get('message', '未找到测试用例'), 404, http_code=404)
            return error_response(result.get('message', '查询失败'))

        return success_response(result.get('data'))

    @staticmethod
    def fetch_case_ids():
        """按筛选条件返回全量用例ID（不分页）"""
        data = request.get_json() or {}
        result = _testcase_acl.fetch_case_ids(data)

        if not result.get('success'):
            return error_response(result.get('message', '查询失败'))

        return success_response(result.get('data'))

    # ---- 用例版本化查询 ----

    @staticmethod
    def list_versions(tc_id):
        result = _testcase_acl.list_versions(tc_id)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到测试用例", 404, http_code=404)
            return error_response(result.get('message', '查询失败'), code=code)
        return success_response(result.get('data'))

    @staticmethod
    def get_version_detail(tc_id, version_id):
        result = _testcase_acl.get_version_detail(tc_id, version_id)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response(result.get('message', '未找到指定版本'), 404, http_code=404)
            return error_response(result.get('message', '查询失败'), code=code)
        return success_response(result.get('data'))

    @staticmethod
    def diff_versions(tc_id):
        from api_gateway.infrastructure.request_adapter import request as _req
        args = _req.args.to_dict() if hasattr(_req, 'args') else {}
        from_version = (args.get('from') or args.get('from_version') or 'current')
        to_version = (args.get('to') or args.get('to_version') or 'current')
        result = _testcase_acl.diff_versions(tc_id, from_version, to_version)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response(result.get('message', '未找到指定版本'), 404, http_code=404)
            return error_response(result.get('message', '对比失败'), code=code)
        return success_response(result.get('data'))

    @staticmethod
    def list_revisions(tc_id):
        from api_gateway.infrastructure.request_adapter import request as _req
        args = _req.args.to_dict() if hasattr(_req, 'args') else {}
        include_snapshot = str(args.get('include_snapshot', '')).lower() in ('1', 'true', 'yes')
        result = _testcase_acl.list_revisions(tc_id, include_snapshot=include_snapshot)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到测试用例", 404, http_code=404)
            return error_response(result.get('message', '查询失败'), code=code)
        return success_response(result.get('data'))

    @staticmethod
    def get_revision_detail(tc_id, revision_no):
        result = _testcase_acl.get_revision_detail(tc_id, revision_no)
        if not result.get('success'):
            code = result.get('code', 400)
            if code == 404:
                return error_response("未找到指定修订", 404, http_code=404)
            return error_response(result.get('message', '查询失败'), code=code)
        return success_response(result.get('data'))
