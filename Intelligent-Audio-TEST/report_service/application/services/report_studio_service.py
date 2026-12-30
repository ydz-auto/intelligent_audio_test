# -*- coding: utf-8 -*-
"""Report Studio 应用服务（INT-673，设计文档 §15.4/§15.5）

CQRS 语义：
- 写侧：create_document / update_document / restore_version / create_export_job
  只写并自动落不可变版本快照（同一数据库事务），不发跨服务事件；
- 读侧：get_document / list_versions / get_chart_data / get_export_job /
  download_export 只读 ReadModel 与事实表，无写副作用。

服务端强制对象级权限（§15.8）：AUTH_MODE=off（user_id=None）时跳过归属校验，
开启认证后文档/图表/导出作业按 created_by 核验，跨账号不可读。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import math
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from difflib import unified_diff
from typing import Any, Dict, List, Optional

from shared.infrastructure.user_context import (
    get_current_user_id,
    get_current_user_is_admin,
)
from shared.models.common_enums import (
    DEFAULT_EXPORT_THEME,
    ReportStudioSourceType,
    StudioExportFormat,
    StudioExportStatus,
    StudioSnapshotReason,
    StudioUploadFormat,
)
from report_service.application.services.report_studio_renderer import (
    EXPORT_MEDIA_TYPES,
    ExportRenderError,
    render_export,
)
from report_service.application.services.raw_report_renderer import (
    RAW_EXPORT_FORMATS,
    render_raw_report,
)
from report_service.config.config import Config
from shared.utils.base_path import configured_base_path, with_base_path

logger = logging.getLogger(__name__)

# 导出作业失效窗口（INT-2471 复审 P2-2）：pending / running 作业超过该时长仍
# 未推进，视为渲染进程中断（后台线程随进程丢失，行永久停在 running），落
# ``failed`` 后按新作业重渲染；否则同参数导出会永远复用那张陈旧行、产物永远
# 拿不到。10 分钟远大于正常渲染时长（毫秒~秒级），不会误伤进行中的作业。
EXPORT_JOB_STALE_SECONDS = 600
EXPORT_STALE_ERROR = '渲染超时：作业长时间未推进，已判失效'
# 已完成作业的复用窗口：只做「防重复点击」的短时幂等；超过窗口再导出会重新渲染，
# 避免渲染器升级后用户永远拿到旧产物（同版本 + 同格式 + 同主题）。
EXPORT_DONE_REUSE_SECONDS = 600

# 原始报告导出的用例上限：全量用例渲染进单文件（HTML 带 details 折叠 / MD
# 分节表格），超出截断并在响应里标记 ``truncated``，避免超大报告把单次
# gRPC 响应和产物撑爆。
RAW_EXPORT_MAX_CASES = 2000

# Studio 时间列的落库口径（INT-2283）：PO 默认值 ``utc8now`` 写进
# ``timestamp without time zone`` 后是东八区墙钟，读回来是无偏移的 naive 值。
# 只在本模块做「距今多久」的判定时按东八区还原，不改任何写库口径。
_STUDIO_DB_TZ = timezone(timedelta(hours=8))


def _md5(*parts: Any) -> str:
    raw = '|'.join(str(p) for p in parts)
    return hashlib.md5(raw.encode('utf-8')).hexdigest()


def _new_id() -> str:
    return str(uuid.uuid4())


def _line_diff(left: str, right: str, max_lines: int = 12) -> List[str]:
    """逐行差异摘要（409 冲突信息用，非语义 diff）。"""
    left_lines = left.splitlines()
    right_lines = right.splitlines()
    diff = list(unified_diff(left_lines, right_lines, lineterm='', n=1))[2:]
    if len(diff) > max_lines:
        diff = diff[:max_lines] + ['...']
    return diff


def _default_repo():
    from report_service.infrastructure.persistence.report_studio_repository import (
        ReportStudioRepositoryImpl,
    )
    return ReportStudioRepositoryImpl()


def _load_report(report_id: int):
    """读取报告聚合根（图表数据事实源；懒导入避免循环依赖）。"""
    from report_service.application.handlers.report_handlers import ReportQueryHandler
    from report_service.application.queries.report_queries import GetReportQuery
    return ReportQueryHandler().handle_get(GetReportQuery(report_id=int(report_id)))


def _report_id_by_task(task_id: int) -> Optional[int]:
    """按任务 ID 取该任务最新未删除报告的 id（导入时 task_id → report_id 关联）。

    复用报告仓储 ``get_by_task``：私有报告对非 owner 不可见时返回 None，
    与报告详情读侧的行级可见性口径一致（不额外开权限口子）。
    """
    from report_service.infrastructure.persistence.report_repository import (
        report_repository,
    )
    aggregate = report_repository.get_by_task(int(task_id))
    return int(aggregate.id) if aggregate is not None else None


class ReportStudioService:
    """Report Studio 应用服务（Query/Command 双侧的领域编排）。"""

    def __init__(self, repo=None):
        self._repo = repo

    @property
    def repo(self):
        if self._repo is None:
            self._repo = _default_repo()
        return self._repo

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    @staticmethod
    def _owner_check(doc) -> Optional[Dict[str, Any]]:
        """对象级权限校验：未认证/管理员放行，跨账号 403。"""
        user_id = get_current_user_id()
        if user_id is None or get_current_user_is_admin():
            return None
        if getattr(doc, 'created_by', None) is not None and int(doc.created_by) != int(user_id):
            return {'success': False, 'message': '无权访问该文档', 'data': None, 'code': 403}
        return None

    @staticmethod
    def _owner_check_export(job) -> Optional[Dict[str, Any]]:
        user_id = get_current_user_id()
        if user_id is None or get_current_user_is_admin():
            return None
        if getattr(job, 'created_by', None) is not None and int(job.created_by) != int(user_id):
            return {'success': False, 'message': '无权访问该导出作业', 'data': None, 'code': 403}
        return None

    @staticmethod
    def _doc_dict(doc, include_content: bool = True) -> Dict[str, Any]:
        data = {
            'doc_id': doc.doc_id,
            'report_id': doc.report_id,
            'title': doc.title,
            'current_version': doc.current_version,
            'etag': doc.etag_hash,
            'chart_refs': list(doc.chart_refs or []),
            'style_prefs': dict(doc.style_prefs or {}),
            'agent_session_id': doc.agent_session_id,
            'created_by': doc.created_by,
            'created_at': doc.created_at,
            'updated_at': doc.updated_at,
            'source_type': doc.source_type,
            'parent_doc_id': doc.parent_doc_id,
            'source_file_path': doc.source_file_path,
            'source_format': doc.source_format,
            'source_file_size': doc.source_file_size,
            # 本次创建是否复用了相同内容的已有草稿（INT-2471 起草幂等）
            'reused': False,
            # 上传件（html/pptx）的鉴权下载引用，前端按沙箱 iframe/下载打开
            'source_download_ref': (
                with_base_path(
                    f'/api/v1/report-studio/documents/{doc.doc_id}/source',
                    configured_base_path() or getattr(Config, 'BASE_PATH', ''))
                if doc.source_file_path else None),
        }
        if include_content:
            data['markdown_content'] = doc.markdown_content
        return data

    @staticmethod
    def _version_dict(v) -> Dict[str, Any]:
        return {
            'id': v.id,
            'doc_id': v.doc_id,
            'version': v.version,
            'parent_version': v.parent_version,
            'snapshot_reason': v.snapshot_reason,
            'created_by': v.created_by,
            'created_at': v.created_at,
            'chart_specs': dict(v.chart_specs or {}),
        }

    # ------------------------------------------------------------------
    # 写侧：文档
    # ------------------------------------------------------------------

    def create_document(self, data: Dict[str, Any]) -> Dict[str, Any]:
        report_id = data.get('report_id')
        if not report_id:
            return {'success': False, 'message': '缺少 report_id', 'data': None, 'code': 400}
        # 校验报告存在（事实源复用报告 7 表）
        aggregate = _load_report(int(report_id))
        if aggregate is None:
            return {'success': False, 'message': '报告不存在', 'data': None, 'code': 404}

        doc_id = data.get('doc_id') or _new_id()
        title = data.get('title') or (getattr(aggregate, 'name', None) or f'报告 {report_id} 草稿')
        markdown = data.get('markdown_content') or ''
        chart_refs = [r for r in (data.get('chart_refs') or []) if isinstance(r, str)]
        style_prefs = dict(data.get('style_prefs') or {})
        agent_session_id = data.get('agent_session_id')
        created_by = get_current_user_id()
        etag = _md5(1, markdown)
        snapshot_reason = StudioSnapshotReason.AI_EDIT.value if agent_session_id \
            else StudioSnapshotReason.MANUAL_EDIT.value

        # 起草幂等（INT-2471）：同一报告 + 同一操作人 + 完全相同的正文再次起草
        # 时复用原文档，不产生第二份文档与版本（重复生成 ≠ 新草稿）。显式传入
        # doc_id 的调用方（迁移 / 导入工具）按自己的 ID 建文档，不参与复用。
        existing = None
        if not data.get('doc_id'):
            try:
                existing = self.repo.find_document_by_content(
                    report_id=int(report_id),
                    source_type=ReportStudioSourceType.PLATFORM_REPORT.value,
                    created_by=created_by, markdown_content=str(markdown))
            except Exception:  # pragma: no cover - 幂等查询失败不阻断正常创建
                logger.warning('查询已有 Studio 草稿失败，按新草稿创建', exc_info=True)
                existing = None
        if existing is not None:
            reused = self._doc_dict(existing)
            reused['reused'] = True
            # 匹配键是正文；同正文但 title / chart_refs / style_prefs 不同时，
            # 旧文档的值会被保留（不静默改身份字段）。把未生效的字段如实列出来，
            # 让调用方知道「传了但没生效」，而不是以为已经改好了（复审 P3-2）。
            ignored = []
            if data.get('title') is not None and str(existing.title) != str(title):
                ignored.append('title')
            if data.get('chart_refs') is not None \
                    and list(existing.chart_refs or []) != chart_refs:
                ignored.append('chart_refs')
            if data.get('style_prefs') is not None \
                    and dict(existing.style_prefs or {}) != style_prefs:
                ignored.append('style_prefs')
            message = '相同内容的 Studio 草稿已存在，已复用原文档'
            if ignored:
                reused['ignored'] = ignored
                message += f'；以下参数未生效：{"、".join(ignored)}（改这些字段请用 studio_edit）'
            return {'success': True, 'message': message,
                    'data': reused, 'code': 0}

        from report_service.domain.entities.report_studio import (
            ReportStudioDocument,
            ReportStudioVersion,
        )
        doc = ReportStudioDocument(
            doc_id=doc_id, report_id=int(report_id), title=str(title),
            markdown_content=markdown, chart_refs=chart_refs, style_prefs=style_prefs,
            current_version=1, etag_hash=etag, agent_session_id=agent_session_id,
            created_by=created_by,
            source_type=ReportStudioSourceType.PLATFORM_REPORT.value,
        )
        version = ReportStudioVersion(
            id=0, doc_id=doc_id, version=1, markdown_content=markdown,
            chart_specs={'chart_refs': chart_refs}, parent_version=None,
            snapshot_reason=snapshot_reason, created_by=created_by,
        )
        try:
            self.repo.create_document(doc, version)
        except Exception as e:
            logger.exception('创建 Report Studio 文档失败')
            return {'success': False, 'message': f'创建文档失败: {e}', 'data': None, 'code': 500}
        return {'success': True, 'message': 'ok', 'data': self._doc_dict(doc), 'code': 0}

    def create_upload_document(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """文件型独立报告导入（3b，设计文档 §6.2 / §6.4）。

        调用方（网关）已完成文件白名单/大小校验与 OSS 落盘，本方法只做领域建
        文档：``source_type='uploaded_file'``、``report_id`` 可空（独立文档库）、
        ``parent_doc_id`` 可空（3c 用）。md 正文进 ``markdown_content`` 并落版本
        快照；html/pptx 只记文件引用与元数据（不做格式转换）。

        ``created_by`` 必须是**导入操作人**（对象级权限按它判定），不得沿用远端
        用户 id；``report_id`` 给定时关联该平台报告（调用方按 task_id 解析）。
        """
        try:
            fmt = StudioUploadFormat(str(data.get('source_format') or '').strip().lower())
        except ValueError:
            supported = ' / '.join(f.value for f in StudioUploadFormat)
            return {'success': False,
                    'message': f'不支持的文件格式，仅支持 {supported}',
                    'data': None, 'code': 400}

        markdown = data.get('markdown_content') or ''
        file_path = data.get('source_file_path') or None
        if fmt is StudioUploadFormat.MD:
            # md 直接进正文，不落文件列（file_path 由网关忽略）
            file_path = None
            if not str(markdown).strip():
                return {'success': False, 'message': 'Markdown 文件内容为空',
                        'data': None, 'code': 400}
        elif not file_path:
            return {'success': False, 'message': '缺少源文件路径',
                    'data': None, 'code': 400}

        report_id = data.get('report_id')
        task_id = data.get('task_id')
        if task_id not in (None, '', 0):
            try:
                task_id = int(task_id)
            except (TypeError, ValueError):
                return {'success': False, 'message': 'task_id 非法',
                        'data': None, 'code': 400}
            # task_id 关联：一个任务的可见报告可能有多份，按最新未删除报告关联；
            # 没有可见报告时不静默建无主文档，让调用方明确处理（404）。
            resolved = _report_id_by_task(task_id)
            if resolved is None:
                return {'success': False,
                        'message': f'任务 {task_id} 下没有可关联的平台报告',
                        'data': {'task_id': task_id}, 'code': 404}
            report_id = resolved
        if report_id not in (None, '', 0):
            # 关联平台报告时校验报告存在（事实源复用报告 7 表）
            try:
                report_id = int(report_id)
            except (TypeError, ValueError):
                return {'success': False, 'message': 'report_id 非法',
                        'data': None, 'code': 400}
            if _load_report(report_id) is None:
                return {'success': False, 'message': '关联的报告不存在',
                        'data': None, 'code': 404}
        else:
            report_id = None

        parent_doc_id = data.get('parent_doc_id') or None
        if parent_doc_id and self.repo.get_document(str(parent_doc_id)) is None:
            return {'success': False, 'message': '父文档不存在',
                    'data': None, 'code': 404}

        title = (data.get('title') or data.get('file_name')
                 or f'导入报告 {fmt.value.upper()}')
        source_file_size = data.get('source_file_size')
        try:
            source_file_size = int(source_file_size) if source_file_size is not None else None
        except (TypeError, ValueError):
            source_file_size = None

        doc_id = data.get('doc_id') or _new_id()
        created_by = get_current_user_id()
        etag = _md5(1, markdown or file_path or '')
        chart_refs: List[str] = []

        from report_service.domain.entities.report_studio import (
            ReportStudioDocument,
            ReportStudioVersion,
        )
        doc = ReportStudioDocument(
            doc_id=doc_id, report_id=report_id, title=str(title),
            markdown_content=str(markdown), chart_refs=chart_refs,
            current_version=1, etag_hash=etag, agent_session_id=None,
            created_by=created_by,
            source_type=ReportStudioSourceType.UPLOADED_FILE.value,
            parent_doc_id=parent_doc_id,
            source_file_path=file_path,
            source_format=fmt.value,
            source_file_size=source_file_size,
        )
        version = ReportStudioVersion(
            id=0, doc_id=doc_id, version=1, markdown_content=str(markdown),
            chart_specs={'chart_refs': chart_refs}, parent_version=None,
            snapshot_reason=StudioSnapshotReason.IMPORT.value, created_by=created_by,
        )
        try:
            self.repo.create_document(doc, version)
        except Exception as e:
            logger.exception('创建导入 Report Studio 文档失败')
            return {'success': False, 'message': f'创建文档失败: {e}',
                    'data': None, 'code': 500}
        return {'success': True, 'message': 'ok', 'data': self._doc_dict(doc), 'code': 0}

    # ------------------------------------------------------------------
    # 读侧：文档
    # ------------------------------------------------------------------

    def list_documents(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """文档列表（INT-1763 §6.4）：report_id / source_type / parent_doc_id 显式过滤。

        过滤条件由调用方显式给出——平台报告详情页的文档列表必须同时带
        ``report_id`` 与 ``source_type='platform_report'``，否则会混入该报告下
        的导入文档；独立文档库用 ``source_type='uploaded_file'``。
        未认证（AUTH_MODE=off）或管理员可见全部，其余按 created_by 只看本人。
        """
        source_type = data.get('source_type')
        if source_type:
            try:
                source_type = ReportStudioSourceType(str(source_type)).value
            except ValueError:
                supported = ' / '.join(s.value for s in ReportStudioSourceType)
                return {'success': False,
                        'message': f'未知的 source_type，仅支持 {supported}',
                        'data': None, 'code': 400}

        report_id = data.get('report_id')
        try:
            report_id = int(report_id) if report_id not in (None, '', 0) else None
        except (TypeError, ValueError):
            return {'success': False, 'message': 'report_id 非法',
                    'data': None, 'code': 400}

        user_id = get_current_user_id()
        created_by = None
        if user_id is not None and not get_current_user_is_admin():
            created_by = int(user_id)

        try:
            limit = min(max(int(data.get('limit') or 100), 1), 500)
            offset = max(int(data.get('offset') or 0), 0)
        except (TypeError, ValueError):
            return {'success': False, 'message': 'limit/offset 非法',
                    'data': None, 'code': 400}

        rows, total = self.repo.list_documents(
            report_id=report_id, source_type=source_type,
            parent_doc_id=data.get('parent_doc_id') or None,
            created_by=created_by, limit=limit, offset=offset)
        return {
            'success': True, 'message': 'ok',
            'data': {
                'items': [self._doc_dict(d, include_content=False) for d in rows],
                'total': total, 'limit': limit, 'offset': offset,
            },
            'code': 0,
        }

    def get_document(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        if not doc_id:
            return {'success': False, 'message': '缺少 doc_id', 'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied
        return {'success': True, 'message': 'ok', 'data': self._doc_dict(doc), 'code': 0}

    # ------------------------------------------------------------------
    # 写侧：编辑（乐观锁）
    # ------------------------------------------------------------------

    def update_document(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        expected_version = data.get('expected_version')
        if not doc_id or expected_version is None:
            return {'success': False, 'message': '缺少 doc_id 或 expected_version', 'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied

        markdown = data.get('markdown_content') or ''
        chart_refs = [r for r in (data.get('chart_refs') or []) if isinstance(r, str)]
        style_prefs = dict(data.get('style_prefs') or {})
        new_version = int(expected_version) + 1
        etag = _md5(new_version, markdown)

        from report_service.domain.entities.report_studio import ReportStudioVersion
        snapshot = ReportStudioVersion(
            id=0, doc_id=str(doc_id), version=new_version, markdown_content=markdown,
            chart_specs={'chart_refs': chart_refs},
            parent_version=int(expected_version),
            snapshot_reason=StudioSnapshotReason.MANUAL_EDIT.value,
            created_by=get_current_user_id(),
        )
        try:
            result = self.repo.update_document(
                str(doc_id), int(expected_version), markdown, chart_refs,
                style_prefs, etag, new_version, snapshot)
        except Exception as e:
            logger.exception('更新 Report Studio 文档失败')
            return {'success': False, 'message': f'更新文档失败: {e}', 'data': None, 'code': 500}
        if result is None:
            current = self.repo.get_document(str(doc_id))
            return {
                'success': False,
                'message': '版本冲突：他人已更新该文档',
                'data': {
                    'expected_version': int(expected_version),
                    'current_version': current.current_version if current else None,
                    'diff': _line_diff(markdown, current.markdown_content if current else ''),
                },
                'code': 409,
            }
        doc = self.repo.get_document(str(doc_id))
        return {'success': True, 'message': 'ok', 'data': self._doc_dict(doc), 'code': 0}

    # ------------------------------------------------------------------
    # 读侧：版本列表
    # ------------------------------------------------------------------

    def list_versions(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        if not doc_id:
            return {'success': False, 'message': '缺少 doc_id', 'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied
        versions = self.repo.list_versions(str(doc_id))
        return {'success': True, 'message': 'ok',
                'data': {'items': [self._version_dict(v) for v in versions],
                         'total': len(versions)}, 'code': 0}

    # ------------------------------------------------------------------
    # 写侧：版本恢复（新版本，不覆盖）
    # ------------------------------------------------------------------

    def restore_version(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        version = data.get('version')
        expected_version = data.get('expected_version')
        if not doc_id or version is None or expected_version is None:
            return {'success': False, 'message': '缺少 doc_id/version/expected_version',
                    'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied
        target = self.repo.get_version(str(doc_id), int(version))
        if target is None:
            return {'success': False, 'message': '历史版本不存在', 'data': None, 'code': 404}

        new_version = int(expected_version) + 1
        new_etag = _md5(new_version, target.markdown_content)
        try:
            result = self.repo.restore_version(
                str(doc_id), int(expected_version), target, new_version, new_etag)
        except Exception as e:
            logger.exception('恢复 Report Studio 文档版本失败')
            return {'success': False, 'message': f'恢复版本失败: {e}', 'data': None, 'code': 500}
        if result is None:
            current = self.repo.get_document(str(doc_id))
            return {
                'success': False,
                'message': '版本冲突：他人已更新该文档',
                'data': {'expected_version': int(expected_version),
                         'current_version': current.current_version if current else None},
                'code': 409,
            }
        doc = self.repo.get_document(str(doc_id))
        return {'success': True, 'message': 'ok', 'data': self._doc_dict(doc), 'code': 0}

    # ------------------------------------------------------------------
    # 读侧：图表数据
    # ------------------------------------------------------------------

    def get_chart_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        chart_id = data.get('chart_id')
        if not doc_id or not chart_id:
            return {'success': False, 'message': '缺少 doc_id 或 chart_id', 'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied
        spec = self.repo.get_chart_spec(str(doc_id), str(chart_id))
        if spec is None:
            return {'success': False, 'message': '图表不存在', 'data': None, 'code': 404}
        if spec.doc_id != str(doc_id):
            return {'success': False, 'message': '图表与文档不匹配', 'data': None, 'code': 403}

        # INT-1763 §6.4：上传文档的图表没有平台报告行（report_id 可空），
        # 不能 int(None) 强转（会抛 TypeError → gRPC 500）；提示重新绑定报告。
        if spec.report_id is None:
            return {
                'success': False,
                'message': '图表未绑定平台报告，需重新绑定报告',
                'data': {'chart_id': spec.chart_id, 'rebind_required': True,
                         'report_id': None},
                'code': 409,
            }

        aggregate = _load_report(int(spec.report_id))
        if aggregate is None:
            return {'success': False, 'message': '来源报告不存在', 'data': None, 'code': 404}
        metric_params = spec.metric_params or {}
        return {
            'success': True,
            'message': 'ok',
            'data': self._compute_chart_data(doc, spec, aggregate, metric_params),
            'code': 0,
        }

    @staticmethod
    def _chart_number(value):
        """把指标取值安全转为有限 float；缺失/非法值返回 None。"""
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            num = float(value)
        else:
            try:
                num = float(value)
            except (TypeError, ValueError):
                return None
        return num if math.isfinite(num) else None

    @staticmethod
    def _iter_metric_pairs(metrics):
        """遍历现行 [{id, metric, value}] 或旧 {metric: value} 指标集合。"""
        if isinstance(metrics, dict):
            for name, value in metrics.items():
                if name is not None:
                    yield str(name), value
            return
        if not isinstance(metrics, list):
            return
        for item in metrics:
            if not isinstance(item, dict):
                continue
            name = item.get('metric')
            if name is None:
                name = item.get('metric_name') or item.get('name')
            if name is None:
                continue
            yield str(name), item.get('value')

    @staticmethod
    def _metric_data_items(raw_metric_data):
        """把 metric_data 归一为条目列表，兼容现行数组与历史 dict/扁平形态。"""
        if isinstance(raw_metric_data, dict):
            if not raw_metric_data:
                return []
            if any(k in raw_metric_data for k in ('metrics', 'categories')):
                return [raw_metric_data]
            if any(k in raw_metric_data for k in (
                    'metric_name', 'avg', 'min', 'max', 'std_dev', 'sample_count')):
                return [raw_metric_data]
            if 'value' in raw_metric_data and (
                    'metric' in raw_metric_data or 'name' in raw_metric_data):
                return [raw_metric_data]
            values = list(raw_metric_data.values())
            if not values or not all(isinstance(v, dict) for v in values):
                return [raw_metric_data]
            # 历史 dict：{resource: {metric: value}}
            if all(not isinstance(vv, dict) for v in values for vv in v.values()):
                return [
                    {'resource': str(resource), 'metrics': [
                        {'metric': str(metric), 'value': value}
                        for metric, value in metrics.items()
                    ]}
                    for resource, metrics in raw_metric_data.items()
                ]
            # 历史 dict：{category: {resource: {metric: value}}}
            items = []
            for category, res_map in raw_metric_data.items():
                if not isinstance(res_map, dict):
                    continue
                for resource, metrics in res_map.items():
                    if not isinstance(metrics, dict):
                        continue
                    items.append({
                        'resource': str(resource),
                        'categories': [{
                            'categoryName': str(category),
                            'metrics': [
                                {'metric': str(metric), 'value': value}
                                for metric, value in metrics.items()
                            ],
                        }],
                    })
            return items
        if isinstance(raw_metric_data, list):
            return raw_metric_data
        return []

    @staticmethod
    def _compute_chart_data(doc, spec, aggregate, metric_params: Dict[str, Any]) -> Dict[str, Any]:
        """按当前报告事实 + ChartSpec 生成图表数据（服务端重新校验指标）。

        仅读取报告 7 表既有统计（full_summary.metric_data / summaries），
        不执行任何用户输入的 JS/SQL/URL 脚本。

        full_summary.metric_data 现行结构为：
          - [{resource, metrics: [{id, metric, value}]}]（资源级总体值）
          - [{resource, categories: [{categoryName, metrics: [...]}]}]（分组值）
        历史扁平形态（metric_name/avg 行）仍保留兼容。
        """
        wanted_raw = metric_params.get('metrics') or []
        if isinstance(wanted_raw, str):
            wanted_raw = [wanted_raw]
        wanted = [str(m) for m in wanted_raw]
        group_by = metric_params.get('group_by') or 'category'

        def _accept(name):
            return not wanted or name in wanted

        overall_values: Dict[str, List[float]] = {}
        legacy_metrics: List[Dict[str, Any]] = []
        group_values: Dict[str, Dict[str, List[float]]] = {}

        def _add_overall(name, value):
            num = ReportStudioService._chart_number(value)
            if num is None or not _accept(name):
                return
            overall_values.setdefault(name, []).append(num)

        def _add_group(group_name, name, value):
            num = ReportStudioService._chart_number(value)
            if num is None or not _accept(name):
                return
            gname = str(group_name) if group_name not in (None, '') else '全部'
            group_values.setdefault(gname, {}).setdefault(name, []).append(num)

        full = aggregate.full_summary or {}
        metric_items = ReportStudioService._metric_data_items(
            full.get('metric_data') or {})

        for item in metric_items:
            if not isinstance(item, dict):
                continue
            is_container = (isinstance(item.get('metrics'), (list, dict))
                            or isinstance(item.get('categories'), list))
            if is_container:
                resource = item.get('resource')
                resource = str(resource) if resource not in (None, '') else ''
                top_pairs = list(ReportStudioService._iter_metric_pairs(
                    item.get('metrics')))
                categories = item.get('categories')
                categories = categories if isinstance(categories, list) else []
                cat_entries = []
                for cat in categories:
                    if not isinstance(cat, dict):
                        continue
                    pairs = list(ReportStudioService._iter_metric_pairs(
                        cat.get('metrics')))
                    if pairs or (
                            cat.get('categoryName') is not None
                            or cat.get('category_name') is not None
                            or cat.get('categoryId') is not None
                            or cat.get('category_id') is not None):
                        cat_entries.append((cat, pairs))
                # 总体指标：优先资源级 metrics，缺失时用分组值兜底
                if top_pairs:
                    for name, value in top_pairs:
                        _add_overall(name, value)
                else:
                    for _cat, pairs in cat_entries:
                        for name, value in pairs:
                            _add_overall(name, value)
                # 分组序列
                if group_by == 'resource':
                    gname = resource or str(
                        item.get('category') or item.get('categoryName')
                        or item.get('category_name') or '全部')
                    if top_pairs:
                        for name, value in top_pairs:
                            _add_group(gname, name, value)
                    else:
                        for _cat, pairs in cat_entries:
                            for name, value in pairs:
                                _add_group(gname, name, value)
                elif cat_entries and group_by == 'category':
                    for cat, pairs in cat_entries:
                        gname = (cat.get('categoryName') or cat.get('category_name')
                                 or cat.get('categoryId') or cat.get('category_id')
                                 or cat.get('name') or '全部')
                        for name, value in pairs:
                            _add_group(gname, name, value)
                elif cat_entries:
                    for cat, pairs in cat_entries:
                        gname = (cat.get(group_by) or item.get(group_by)
                                 or cat.get('categoryName')
                                 or cat.get('category_name')
                                 or cat.get('categoryId')
                                 or cat.get('category_id') or '全部')
                        for name, value in pairs:
                            _add_group(gname, name, value)
                else:
                    if group_by == 'category':
                        gname = (item.get('category') or item.get('categoryName')
                                 or item.get('category_name')
                                 or item.get('categoryId')
                                 or item.get('category_id') or '全部')
                    else:
                        gname = (item.get(group_by) or item.get('category')
                                 or item.get('categoryName')
                                 or item.get('category_name')
                                 or resource or '全部')
                    for name, value in top_pairs:
                        _add_group(gname, name, value)
                continue

            # 扁平行：{metric, value, category/resource...}
            if 'metric' in item or (
                    'value' in item and 'avg' not in item):
                name = (item.get('metric') or item.get('metric_name')
                        or item.get('name'))
                if name is None:
                    continue
                name = str(name)
                if not _accept(name):
                    continue
                value = item.get('value')
                _add_overall(name, value)
                resource = item.get('resource')
                if group_by == 'resource':
                    gname = (resource or item.get(group_by)
                             or item.get('category') or '全部')
                elif group_by == 'category':
                    gname = (item.get('category') or item.get('category_name')
                             or item.get('categoryName')
                             or item.get('categoryId')
                             or item.get('category_id')
                             or item.get(group_by) or resource or '全部')
                else:
                    gname = (item.get(group_by) or item.get('category')
                             or item.get('category_name')
                             or item.get('categoryName')
                             or resource or '全部')
                _add_group(gname, name, value)
                continue

            # 历史扁平摘要行：{metric_name/name, avg, min, max, std_dev, sample_count}
            name = str(item.get('metric_name') or item.get('name') or 'overall')
            if not _accept(name):
                continue
            avg = ReportStudioService._chart_number(item.get('avg')) or 0.0
            row = {
                'name': name,
                'avg': avg,
                'min': ReportStudioService._chart_number(item.get('min')) or 0.0,
                'max': ReportStudioService._chart_number(item.get('max')) or 0.0,
                'std_dev': ReportStudioService._chart_number(
                    item.get('std_dev')) or 0.0,
                'sample_count': int(item.get('sample_count') or 0),
            }
            legacy_metrics.append(row)
            if group_by == 'resource':
                gname = (item.get('resource') or item.get(group_by)
                         or item.get('category') or '全部')
            else:
                gname = (item.get(group_by) or item.get('category')
                         or item.get('category_name') or item.get('categoryName')
                         or '全部')
            _add_group(gname, name, avg)

        # 总体指标：历史摘要行原样透出，现行结构按资源值汇总
        metrics = list(legacy_metrics)
        for name, values in overall_values.items():
            if not values:
                continue
            avg = sum(values) / len(values)
            variance = sum((value - avg) ** 2 for value in values) / len(values)
            metrics.append({
                'name': name,
                'avg': avg,
                'min': min(values),
                'max': max(values),
                'std_dev': variance ** 0.5,
                'sample_count': len(values),
            })

        # 分组维度（category/resource/其他）：同一分组下多资源取平均
        groups: Dict[str, Dict[str, Any]] = {}
        for gname, metric_values in group_values.items():
            bucket = groups.setdefault(gname, {'name': gname, 'metrics': {}})
            for name, values in metric_values.items():
                if values:
                    bucket['metrics'][name] = sum(values) / len(values)

        for s in (aggregate.summaries or []):
            if wanted and s.metric_name not in wanted:
                continue
            meta = dict(s.metadata or {})
            gname = str(meta.get(group_by) or meta.get('category') or '全部')
            bucket = groups.setdefault(gname, {'name': gname, 'metrics': {}})
            bucket['metrics'].setdefault(s.metric_name, s.metric_value)

        return {
            'chart_id': spec.chart_id,
            'doc_id': doc.doc_id,
            'report_id': spec.report_id,
            'title': f'{doc.title} 图表',
            'spec_version': spec.version,
            'metrics': metrics,
            'series': [
                {'name': g['name'], 'metrics': g['metrics']}
                for g in groups.values()
            ],
            'metric_params': metric_params,
        }

    # ------------------------------------------------------------------
    # 写侧：导出异步作业
    # ------------------------------------------------------------------

    def create_export_job(self, data: Dict[str, Any]) -> Dict[str, Any]:
        doc_id = data.get('doc_id')
        version = data.get('version')
        fmt = data.get('format')
        if not doc_id or version is None or not fmt:
            return {'success': False, 'message': '缺少 doc_id/version/format',
                    'data': None, 'code': 400}
        try:
            fmt_value = StudioExportFormat(fmt).value
        except ValueError:
            return {'success': False, 'message': f'不支持的导出格式: {fmt}',
                    'data': None, 'code': 400}
        doc = self.repo.get_document(str(doc_id))
        if doc is None:
            return {'success': False, 'message': '文档不存在', 'data': None, 'code': 404}
        denied = self._owner_check(doc)
        if denied:
            return denied
        # 固定文档版本：目标版本必须存在（允许导出当前版或任一历史版）
        target = self.repo.get_version(str(doc_id), int(version))
        if target is None:
            return {'success': False, 'message': f'文档版本 {version} 不存在',
                    'data': None, 'code': 404}

        theme = str(data.get('theme') or DEFAULT_EXPORT_THEME)
        actor_id = get_current_user_id()
        # 导出幂等（INT-2471）：同文档版本 + 同格式 + 同主题 + **同操作人**的
        # 进行中 / 已完成作业复用，不重复渲染出第二份文件；失败、产物缺失或
        # 超时未推进才重建（重试语义）。操作人维度是必须的（复审 P2-1）：
        # 作业按 created_by 鉴权下载，复用他人作业只会拿到一个 403 的引用。
        try:
            reusable = self.repo.find_latest_export_job(
                str(doc_id), int(version), fmt_value, theme,
                created_by=actor_id)
        except Exception:  # pragma: no cover - 幂等查询失败不阻断正常创建
            logger.warning('查询已有导出作业失败，按新作业创建', exc_info=True)
            reusable = None
        # 兜底校验归属（P2-1）：即使仓储实现口径变化，也绝不把他人作业返回给
        # 当前调用方；不复用即按新作业重渲染。
        if reusable is not None and self._owner_check_export(reusable) is not None:
            logger.warning('导出作业 %s 不属于当前操作人，按新作业创建',
                           reusable.export_id)
            reusable = None
        # 陈旧作业（P2-2）：进程中断后停在 pending / running 的行落 failed，
        # 本次按新作业重建，避免同参数导出永久卡在同一张陈旧行上。
        if reusable is not None and self._expire_stale_export(reusable):
            reusable = None
        if reusable is not None and self._reusable_export(reusable):
            payload = self._export_job_dict(reusable)
            payload['reused'] = True
            return {'success': True, 'message': 'ok', 'data': payload, 'code': 0}

        export_id = _new_id()
        from report_service.domain.entities.report_studio import ReportStudioExportJob
        job = ReportStudioExportJob(
            export_id=export_id, doc_id=str(doc_id), version=int(version),
            format=fmt_value, theme=str(theme), status=StudioExportStatus.PENDING.value,
            progress=0, created_by=actor_id,
        )
        try:
            self.repo.create_export_job(job)
        except Exception as e:
            logger.exception('创建导出作业失败')
            return {'success': False, 'message': f'创建导出作业失败: {e}',
                    'data': None, 'code': 500}

        # 后台线程渲染（作业记录持久化，线程退出不影响记录查询）
        t = threading.Thread(
            target=self._run_export_job, args=(export_id, fmt_value, theme),
            daemon=True, name=f'report-studio-export-{export_id[:8]}')
        t.start()
        return {'success': True, 'message': 'ok',
                'data': self._export_job_dict(job), 'code': 0}

    def create_raw_report_export(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """平台原始报告导出：全量用例明细渲染为静态 HTML / MD，同步落盘。

        与 ``create_export_job``（Studio 文档异步作业）的区别：
        - 数据源是平台报告（``GET /reports/{id}`` 同口径的详情 + 全量用例），
          不是 Studio 文档的 Markdown；
        - 同步渲染、直接登记为 ``done``（毫秒~秒级，无需后台线程）；
        - 产物走同一导出作业表与下载通道（``created_by`` 归属鉴权）。

        ``doc_id`` 用 ``raw:<report_id>`` 占位：导出作业表以 ``doc_id`` 为必填
        外键形态，这里不对应任何 Studio 文档；查询 / 下载只按 ``export_id`` 走，
        不会被文档接口误读。
        """
        report_id = data.get('report_id')
        fmt = data.get('format')
        if report_id is None or not fmt:
            return {'success': False, 'message': '缺少 report_id/format',
                    'data': None, 'code': 400}
        try:
            report_id = int(report_id)
        except (TypeError, ValueError):
            return {'success': False, 'message': f'report_id 必须是整数：{report_id}',
                    'data': None, 'code': 400}
        fmt_value = str(fmt).strip().lower()
        if fmt_value not in RAW_EXPORT_FORMATS:
            supported = ' / '.join(RAW_EXPORT_FORMATS)
            return {'success': False,
                    'message': f'不支持的原始报告导出格式: {fmt}（仅支持 {supported}）',
                    'data': None, 'code': 400}
        theme = str(data.get('theme') or DEFAULT_EXPORT_THEME)

        # 取数：报告详情（与 GET /reports/{id} 同口径）+ 全量用例
        from report_service.application.handlers.report_handlers import ReportQueryHandler
        from report_service.application.queries.report_queries import GetReportQuery
        handler = ReportQueryHandler()
        aggregate = handler.handle_get(GetReportQuery(report_id=report_id))
        if aggregate is None:
            return {'success': False, 'message': '报告不存在或无权访问',
                    'data': None, 'code': 404}
        detail = self._load_raw_report_detail(handler, report_id, aggregate)
        cases_payload = handler.handle_get_report_cases(report_id, {
            'page': 1, 'per_page': RAW_EXPORT_MAX_CASES})
        cases = cases_payload.get('items') or []
        total_cases = int(cases_payload.get('total') or 0)
        if total_cases > RAW_EXPORT_MAX_CASES:
            logger.warning('原始报告导出截断：report_id=%s total=%s max=%s',
                           report_id, total_cases, RAW_EXPORT_MAX_CASES)

        try:
            content, ext, _mime = render_raw_report(
                detail, cases, fmt_value, title=detail.get('name'))
        except Exception as exc:  # 渲染异常按作业失败
            logger.exception('原始报告渲染失败: report_id=%s', report_id)
            return {'success': False, 'message': f'渲染失败: {exc}',
                    'data': None, 'code': 500}

        export_id = _new_id()
        export_dir = self._export_dir()
        os.makedirs(export_dir, exist_ok=True)
        file_path = os.path.join(export_dir, f'{export_id}{ext}')
        try:
            with open(file_path, 'wb') as f:
                f.write(content)
        except OSError as exc:
            logger.exception('原始报告导出写文件失败: report_id=%s', report_id)
            return {'success': False, 'message': f'写入产物失败: {exc}',
                    'data': None, 'code': 500}

        from report_service.domain.entities.report_studio import ReportStudioExportJob
        job = ReportStudioExportJob(
            export_id=export_id, doc_id=f'raw:{report_id}', version=1,
            format=fmt_value, theme=theme,
            status=StudioExportStatus.DONE.value, progress=100,
            file_path=file_path, created_by=get_current_user_id(),
        )
        try:
            self.repo.create_export_job(job)
        except Exception as exc:
            logger.exception('登记原始报告导出作业失败: report_id=%s', report_id)
            try:
                os.remove(file_path)
            except OSError:
                pass
            return {'success': False, 'message': f'登记导出作业失败: {exc}',
                    'data': None, 'code': 500}
        payload = self._export_job_dict(job)
        payload['reused'] = False
        payload['report_id'] = report_id
        payload['case_count'] = len(cases)
        payload['truncated'] = total_cases > RAW_EXPORT_MAX_CASES
        return {'success': True, 'message': 'ok', 'data': payload, 'code': 0}

    def _load_raw_report_detail(self, handler, report_id: int, aggregate) -> Dict[str, Any]:
        """组装原始报告导出用的详情（字段与 ``GET /reports/{id}`` 的 data 同口径）。

        ``load_full_report_data`` 返回扁平结构（计数在顶层），这里把四个计数
        包进 ``summary`` 以对齐详情接口形态；其余 ``all_metrics`` / ``metric_data``
        / ``case_type_stats`` 原样透传给渲染器。汇总数据缺失时（未迁移的报告）
        降级为聚合根上的字段，不阻断导出。
        """
        detail = dict(self._load_summary_data(report_id) or {})
        # 与详情接口同口径：比率类维度统一换算为百分数后再渲染
        from report_service.application.services.normalize import (
            normalize_percent_metric_values,
        )
        detail = normalize_percent_metric_values(detail)
        detail.setdefault('id', report_id)
        detail.setdefault('name', getattr(aggregate, 'name', None) or f'报告 {report_id}')
        detail.setdefault('status', getattr(aggregate, 'status', None))
        detail.setdefault('type', getattr(aggregate, 'type', None))
        summary = {
            'total_cases': detail.pop('total_cases', None),
            'completed_cases': detail.pop('completed_cases', None),
            'failed_cases': detail.pop('failed_cases', None),
            'pass_rate': detail.pop('pass_rate', None),
        }
        if all(v is None for v in summary.values()):
            summary = {
                'total_cases': getattr(aggregate, 'total_cases', None),
                'completed_cases': getattr(aggregate, 'completed_cases', None),
                'failed_cases': getattr(aggregate, 'failed_cases', None),
                'pass_rate': getattr(aggregate, 'pass_rate', None),
            }
        detail['summary'] = {k: v for k, v in summary.items() if v is not None}
        return detail

    def _load_summary_data(self, report_id: int) -> Optional[Dict[str, Any]]:
        try:
            from report_service.infrastructure.persistence.report_repository import (
                report_repository,
            )
            return report_repository.load_full_report_data(report_id)
        except Exception:
            logger.warning('读取报告汇总数据失败: report_id=%s', report_id, exc_info=True)
            return None

    def _run_export_job(self, export_id: str, fmt: str, theme: str) -> None:
        """后台执行导出：渲染 → 写文件 → 更新作业状态。"""
        try:
            self.repo.update_export_job(
                export_id, status=StudioExportStatus.RUNNING.value, progress=10)
            job = self.repo.get_export_job(export_id)
            if job is None:
                return
            doc = self.repo.get_document(job.doc_id)
            if doc is None:
                self.repo.update_export_job(
                    export_id, status=StudioExportStatus.FAILED.value,
                    error='文档不存在', progress=100)
                return
            target = self.repo.get_version(job.doc_id, job.version) or doc
            markdown = target.markdown_content or doc.markdown_content

            try:
                content, ext, _mime = render_export(
                    markdown, fmt, theme, doc.title)
            except ExportRenderError as exc:
                self.repo.update_export_job(
                    export_id, status=StudioExportStatus.FAILED.value,
                    error=str(exc), progress=100)
                return

            export_dir = self._export_dir()
            os.makedirs(export_dir, exist_ok=True)
            filename = f'{export_id}{ext}'
            file_path = os.path.join(export_dir, filename)
            with open(file_path, 'wb') as f:
                f.write(content)
            self.repo.update_export_job(
                export_id, status=StudioExportStatus.DONE.value,
                file_path=file_path, progress=100)
        except Exception as e:
            logger.exception('导出作业执行失败: %s', export_id)
            try:
                self.repo.update_export_job(
                    export_id, status=StudioExportStatus.FAILED.value,
                    error=str(e), progress=100)
            except Exception:
                logger.exception('更新导出作业失败状态失败')

    @staticmethod
    def _export_dir() -> str:
        base = getattr(Config, 'REPORT_STUDIO_EXPORT_DIR', None) or 'report_studio_exports'
        return os.path.abspath(base)

    @staticmethod
    def _export_age_seconds(job) -> Optional[float]:
        """作业距最后一次推进的秒数；无可用时间戳时返回 None（无法判定）。

        库侧口径已实测：部署库会话时区为 Asia/Shanghai（``SHOW timezone``），
        ``utc8now`` 写入后读回的是东八区墙钟 naive 值，因此按 +8 还原。应用与
        库有时钟偏差时年龄可能为负，负值小于阈值 → 按「未陈旧」处理。
        """
        raw = getattr(job, 'updated_at', None) or getattr(job, 'created_at', None)
        if not raw:
            return None
        try:
            moment = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=_STUDIO_DB_TZ)
        return (datetime.now(timezone.utc) - moment.astimezone(timezone.utc)).total_seconds()

    def _expire_stale_export(self, job) -> bool:
        """进行中作业超过失效窗口：落 ``failed`` 并返回 True（调用方按新作业重建）。

        只对 pending / running 判定：终态作业不复用是 ``_reusable_export`` 的
        职责，这里不改写它们的状态。
        """
        if job.status not in (StudioExportStatus.PENDING.value,
                              StudioExportStatus.RUNNING.value):
            return False
        age = self._export_age_seconds(job)
        if age is None or age < EXPORT_JOB_STALE_SECONDS:
            return False
        logger.warning('导出作业 %s 已 %.0fs 未推进（阈值 %ss），判定失效',
                       job.export_id, age, EXPORT_JOB_STALE_SECONDS)
        try:
            self.repo.update_export_job(
                job.export_id, status=StudioExportStatus.FAILED.value,
                error=EXPORT_STALE_ERROR, progress=100)
        except Exception:  # pragma: no cover - 落 failed 失败也应允许重建
            logger.warning('把陈旧导出作业落 failed 失败，仍按新作业重建',
                           exc_info=True)
        return True

    def _reusable_export(self, job) -> bool:
        """导出作业可否复用（INT-2471 幂等口径）。

        - 进行中（pending / running）：复用，避免同一产物并发重复渲染
          （陈旧行由 ``_expire_stale_export`` 先判失效，不在此处放行）；
        - 已完成（done）：产物文件仍在且未超过 ``EXPORT_DONE_REUSE_SECONDS``
          才复用——短窗口防重复点击，长期保留会让渲染器升级后的旧产物永远
          无法被重新生成（同参数导出永远命中旧文件）；
        - 失败（failed）：不复用，允许重新渲染。
        """
        if job.status in (StudioExportStatus.PENDING.value,
                          StudioExportStatus.RUNNING.value):
            return True
        if job.status == StudioExportStatus.DONE.value:
            if not job.file_path or not os.path.exists(job.file_path):
                return False
            age = self._export_age_seconds(job)
            return age is not None and age <= EXPORT_DONE_REUSE_SECONDS
        return False

    @staticmethod
    def _export_job_dict(job) -> Dict[str, Any]:
        return {
            'export_id': job.export_id,
            'doc_id': job.doc_id,
            'version': job.version,
            'format': job.format,
            'theme': job.theme,
            'status': job.status,
            'progress': job.progress,
            'error': job.error,
            'created_by': job.created_by,
            'created_at': job.created_at,
            'updated_at': job.updated_at,
            # 下载引用：网关层据此拼接鉴权下载路径
            'download_ref': with_base_path(
                f'/api/v1/report-studio/exports/{job.export_id}/download',
                configured_base_path() or getattr(Config, 'BASE_PATH', '')),
            # 本次创建是否复用了同文档版本 + 同格式 + 同主题的已有作业（INT-2471）
            'reused': False,
        }

    # ------------------------------------------------------------------
    # 读侧：导出作业
    # ------------------------------------------------------------------

    def get_export_job(self, data: Dict[str, Any]) -> Dict[str, Any]:
        export_id = data.get('export_id')
        if not export_id:
            return {'success': False, 'message': '缺少 export_id', 'data': None, 'code': 400}
        job = self.repo.get_export_job(str(export_id))
        if job is None:
            return {'success': False, 'message': '导出作业不存在', 'data': None, 'code': 404}
        denied = self._owner_check_export(job)
        if denied:
            return denied
        return {'success': True, 'message': 'ok', 'data': self._export_job_dict(job), 'code': 0}

    def download_export(self, data: Dict[str, Any]) -> Dict[str, Any]:
        export_id = data.get('export_id')
        if not export_id:
            return {'success': False, 'message': '缺少 export_id', 'data': None, 'code': 400}
        job = self.repo.get_export_job(str(export_id))
        if job is None:
            return {'success': False, 'message': '导出作业不存在', 'data': None, 'code': 404}
        denied = self._owner_check_export(job)
        if denied:
            return denied
        if job.status != StudioExportStatus.DONE.value:
            return {'success': False, 'message': f'作业未完成（{job.status}）',
                    'data': None, 'code': 400}
        if not job.file_path or not os.path.exists(job.file_path):
            return {'success': False, 'message': '产物文件缺失', 'data': None, 'code': 404}
        try:
            with open(job.file_path, 'rb') as f:
                content = f.read()
        except OSError as e:
            return {'success': False, 'message': f'读取产物失败: {e}',
                    'data': None, 'code': 500}
        # MIME 取渲染器的唯一事实源（md / html / pdf / pptx 四格式）
        _ext, mime = EXPORT_MEDIA_TYPES.get(
            job.format, ('.bin', 'application/octet-stream'))
        filename = os.path.basename(job.file_path)
        return {
            'success': True, 'message': 'ok',
            'data': {
                'content_base64': base64.b64encode(content).decode('ascii'),
                'mime_type': mime,
                'filename': filename,
                'export_id': export_id,
            },
            'code': 0,
        }


report_studio_service = ReportStudioService()
