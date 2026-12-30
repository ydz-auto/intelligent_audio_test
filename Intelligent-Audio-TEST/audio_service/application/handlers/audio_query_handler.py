# -*- coding: utf-8 -*-
"""音频查询处理器（CQRS 读侧）。

接收 Query 对象，委托仓储返回领域实体/DTO。
依赖 domain/repositories ABC 接口，不直接 import ORM。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

from shared.infrastructure.storage import storage

from audio_service.domain.repositories import AudioRepositoryInterface
from audio_service.application.queries.audio_queries import (
    ListAudiosQuery,
    GetAudioQuery,
    GetAudiosByIdsQuery,
    GetAudioByMD5Query,
    GetAllAudioIdsQuery,
    GetAllAudioTagsQuery,
    StreamAudioQuery,
    StreamAudioByPathQuery,
    GetAudioAlgorithmsQuery,
    GetAudioFolderTreeQuery,
    GetAudioSpeakersQuery,
    GetAudioPlaybackHistoryQuery,
    AnalyzeAudioFeaturesQuery,
    AssessAudioQualityQuery,)

logger = logging.getLogger(__name__)


def _visible_check_fail(audio, denied_code: int = 404):
    """音频读路径可见性校验（INT-564）：私有非 owner 返回 404，其余返回 None。

    与数据可见性设计文档 §三读路径口径一致：详情/stream 等单资源读对私有
    非 owner 按不存在处理（防探测）。admin 豁免（check_visible 内部短路）。
    """
    from shared.infrastructure.visibility_filter import check_visible
    from shared.infrastructure.user_context import (
        get_current_user_id,
        get_current_user_is_admin,
    )
    try:
        check_visible(
            getattr(audio, 'created_by_user_id', None),
            getattr(audio, 'visibility', 'shared') or 'shared',
            get_current_user_id(),
            get_current_user_is_admin(),
        )
        return None
    except PermissionError as e:
        return _fail(str(e), denied_code)


def _ok(data: Any = None, message: str = 'Success', code: int = 200) -> Dict[str, Any]:
    return {'success': True, 'message': message, 'data': data, 'code': code}


def _fail(message: str, code: int = 400, data: Any = None) -> Dict[str, Any]:
    return {'success': False, 'message': message, 'data': data, 'code': code}


def _audio_to_dict(audio, tags=None, annotations=None) -> dict:
    """将 AudioAggregate 序列化为 dict（用于接口层响应）。"""
    return {
        'id': audio.id,
        'name': audio.filename,
        'original_filename': audio.original_filename,
        'file_path': audio.file_path,
        'duration': audio.duration,
        'size': audio.file_size,
        'sample_rate': audio.sample_rate,
        'channels': audio.channels,
        'bitrate': audio.bitrate,
        'format': audio.audio_format,
        'audio_type': audio.audio_type,
        'asr_text': audio.asr_text,
        'description': audio.description,
        'source_language': audio.source_language,
        'md5': audio.md5,
        'visibility': audio.visibility,
        'created_by_user_id': audio.created_by_user_id,
        'tags': tags or [],
        'annotations': annotations or [],
        'created_at': audio.created_at.isoformat() if audio.created_at else None,
        'updated_at': audio.updated_at.isoformat() if audio.updated_at else None,
    }


# 音频统计短 TTL 缓存（key=(user_id, is_admin) → (时间戳, 统计 dict)）：
# 见 AudioQueryHandler._cached_audio_stats，避免列表请求高频全表聚合。
_STATS_CACHE_TTL_S = 30
_stats_cache: Dict[tuple, tuple] = {}
# 同一用户 key 的并发未命中收敛（single-flight）：TTL 到期瞬间 20 并发
# 同时未命中会打 20 次全表聚合，串行化后仅一次回源、其余复用结果。
_stats_cache_lock = threading.Lock()


class AudioQueryHandler:
    """音频读查询处理器。

    依赖注入 AudioRepositoryInterface（ABC），不直接 import 具体仓储类。
    """

    def __init__(self, repository: AudioRepositoryInterface = None) -> None:
        if repository is None:
            from audio_service.infrastructure.persistence.audio_repository import audio_repository
            repository = audio_repository
        self.repo = repository
        # ACL 仓储（跨域只读查询）
        from audio_service.infrastructure.acl.task_acl_repository import (
            TaskACLRepositoryImpl,
        )
        self._task_acl = TaskACLRepositoryImpl()

    def _cached_audio_stats(self) -> dict:
        """音频统计短 TTL 缓存（按用户 + admin 区分）。

        handle_list_audios 每次请求都调 get_audio_stats 做全表聚合（sum size/duration
        + 今日上传数），翻页/搜索会高频触发全表扫描。统计口径与可见性相关
        （INT-423 只统计可见行），故缓存 key 必须含 user_id + is_admin，不能跨用户
        复用；TTL 内复用，上传/删除后最多延迟一个 TTL 生效，可接受。
        """
        from shared.infrastructure.user_context import (
            get_current_user_id,
            get_current_user_is_admin,
        )
        key = (get_current_user_id(), get_current_user_is_admin())
        now = time.time()
        hit = _stats_cache.get(key)
        if hit is not None and now - hit[0] < _STATS_CACHE_TTL_S:
            return hit[1]
        with _stats_cache_lock:
            now = time.time()
            hit = _stats_cache.get(key)
            if hit is not None and now - hit[0] < _STATS_CACHE_TTL_S:
                return hit[1]
            stats = self.repo.get_audio_stats()
            _stats_cache[key] = (now, stats)
            return stats

    def handle_get_all_tags(self, query: GetAllAudioTagsQuery) -> Dict[str, Any]:
        tag_names = self.repo.get_all_tag_names()
        return _ok(data={'items': tag_names, 'total': len(tag_names)})

    def handle_list_audios(self, query: ListAudiosQuery) -> Dict[str, Any]:
        try:
            pagination = self.repo.list_audios(query.params)
            audios = pagination.items

            audio_ids = [a.id for a in audios]
            tags_map = self.repo.get_audio_tags_map(audio_ids) if audio_ids else {}
            ann_map = self.repo.get_annotations_map(audio_ids) if audio_ids else {}

            items = []
            for audio in audios:
                items.append(_audio_to_dict(
                    audio,
                    tags_map.get(audio.id, []),
                    ann_map.get(audio.id, []),
                ))

            stats = self._cached_audio_stats()
            total_size = stats.get('total_size', 0)
            total_duration = stats.get('total_duration', 0)
            today_uploads = stats.get('today_uploads', 0)

            if total_size < 1024:
                size_str = f"{total_size} B"
            elif total_size < 1024 * 1024:
                size_str = f"{total_size/1024:.2f} KB"
            else:
                size_str = f"{total_size/(1024*1024):.2f} MB"

            mins, secs = divmod(int(total_duration), 60)
            duration_str = f"{mins}:{secs:02d}"

            return _ok(data={
                'items': items,
                'total': pagination.total,
                'page': pagination.page,
                'per_page': pagination.per_page,
                'pages': pagination.pages,
                'stats': {
                    'total_files': pagination.total,
                    'total_size': size_str,
                    'total_duration': duration_str,
                    'today_uploads': today_uploads,
                },
            })
        except Exception as e:
            return _fail(str(e))

    def handle_get_audio(self, query: GetAudioQuery) -> Dict[str, Any]:
        # INT-564 详情读 owner 校验（数据可见性设计文档 §三）：私有音频非 owner
        # 按不存在处理（404，防探测），admin 豁免。宿主语境（用例 preview/playback、
        # 用例导出）在网关宿主边界侧改用批量 permissive 读通道（by-ids，规划师
        # 宿主优先裁定），不经过本严格详情读，保证「能见宿主即可见其引用音频」。
        audio = self.repo.get_audio(query.audio_id)
        if not audio:
            return _fail('音频文件不存在', 404)
        denied = _visible_check_fail(audio, 404)
        if denied:
            return denied

        tags = self.repo.get_audio_tag_names(audio.id)
        annotations = [
            {
                'format': ann.format,
                'code': ann.code,
                'data': ann.data,
                'source_language': ann.source_language,
                'target_language': ann.target_language,
            }
            for ann in self.repo.get_annotations_by_audio(audio.id)
        ]

        return _ok(data=_audio_to_dict(audio, tags, annotations))

    def handle_get_by_ids(self, query: GetAudiosByIdsQuery) -> Dict[str, Any]:
        if not query.ids:
            return _ok(data=[])

        # INT-564：by_ids 为宿主语境批量回填通道（用例编辑模态窗回填音频元数据、
        # 批量标注匹配），按规划师宿主优先裁定不做二次 owner 过滤；音频列表/
        # 单条详情（audio_bp 直连端点）才是严格校验边界。
        audio_ids = [int(aid) if str(aid).isdigit() else aid for aid in query.ids]
        audios = self.repo.get_audios_by_ids(audio_ids)
        if not audios:
            return _ok(data=[])

        audio_id_list = [audio.id for audio in audios]
        tags_map = self.repo.get_audio_tags_map(audio_id_list)
        annotations_map = self.repo.get_annotations_map(audio_id_list)

        results = [
            _audio_to_dict(
                audio,
                tags_map.get(audio.id, []),
                annotations_map.get(audio.id, []),
            )
            for audio in audios
        ]

        return _ok(data=results)

    def handle_resolve_by_names(self, names: List[str]) -> Dict[str, Any]:
        """按 name/original_filename 精确解析音频（宿主播放配置回填用）。

        与 by_ids 同属宿主语境通道：不做 owner 可见性过滤 —— 执行机播放的用例
        可能引用私有音频，宿主侧本就能直接取到文件。
        """
        results = []
        seen = set()
        for name in names or []:
            if not name:
                continue
            audio = self.repo.find_audio_by_name(name)
            if not audio or audio.id in seen:
                continue
            seen.add(audio.id)
            results.append(_audio_to_dict(audio, [], []))
        return _ok(data=results)

    def handle_get_by_md5(self, query: GetAudioByMD5Query) -> Dict[str, Any]:
        if not query.md5_list:
            return _ok(data={})

        audios = self.repo.get_audios_by_md5_list(query.md5_list)
        result = {}
        for audio in audios:
            result[audio.md5] = {
                'id': audio.id,
                'name': audio.filename,
            }
        return _ok(data=result)

    def handle_get_all_ids(self, query: GetAllAudioIdsQuery) -> Dict[str, Any]:
        ids = self.repo.get_all_audio_ids(query.params)
        return _ok(data={'ids': ids, 'total': len(ids)})

    def handle_get_audio_speakers(self, query: GetAudioSpeakersQuery) -> Dict[str, Any]:
        """批量提取音频 diarization 标注 speaker 集合（INT-99 混音 speakers_map 源）

        提取口径与 E2E `build_speakers_map_from_dry_audios` 同源
        （audio_timeline.speakers_from_annotation_data 纯函数复用）；
        无标注音频返回空集合，键统一字符串化（JSON 往返对齐）。
        """
        from shared.audio_mix.timeline import (
            speakers_from_annotation_data,
        )

        audio_ids = []
        for aid in (query.audio_ids or []):
            try:
                audio_ids.append(int(aid))
            except (TypeError, ValueError):
                continue
        audio_ids = sorted(set(audio_ids))
        if not audio_ids:
            return _ok(data={'speakers_map': {}})

        annotations_map = self.repo.get_annotations_map(audio_ids)
        speakers_map = {}
        for audio_id in audio_ids:
            speakers: set = set()
            for ann in annotations_map.get(audio_id, []):
                speakers |= speakers_from_annotation_data(ann.get('data'))
            speakers_map[str(audio_id)] = sorted(speakers)
        return _ok(data={'speakers_map': speakers_map})

    def handle_get_playback_history(self, query: GetAudioPlaybackHistoryQuery) -> Dict[str, Any]:
        """分页查询音频播放历史（INT-782#2，播放时间倒序）。"""
        try:
            data = self.repo.list_playback_history(query.audio_id, query.params or {})
            return _ok(data=data)
        except Exception as e:
            logger.error(f"查询播放历史失败: {e}", exc_info=True)
            return _fail(f'查询播放历史失败: {e}')

    def handle_stream_audio(self, query: StreamAudioQuery) -> Dict[str, Any]:
        # INT-564：audio_id 命中音频记录为 audio_bp 直连流式访问 → 严格可见性
        # 校验（私有非 owner 404）；audio_id 实为 testcase_id（宿主语境用例播放）
        # 时走用例 config 解析，维持宿主优先只读豁免。
        host_context = False
        audio = self.repo.get_audio_with_deleted(query.audio_id)

        if not audio or audio.deleted:
            # audio_id 实为 testcase_id：从用例 config 解析真实 audio_id
            # （用例纯数据化：音频取 config.rounds[].audios，不再区分 api/e2e 口径）
            from shared.utils.testcase_helpers import collect_audios
            tc = self._task_acl.get_testcase_by_id(query.audio_id)
            tc_config = (tc.config or {}) if tc else {}
            if tc:
                target_audio_config = next(
                    (c for c in collect_audios(tc_config) if c.get('audio_id')), None)
                if target_audio_config:
                    target_audio_id = target_audio_config.get('audio_id')
                    if target_audio_id:
                        host_context = True
                        audio = self.repo.get_audio_with_deleted(target_audio_id)

        if not audio or audio.deleted:
            return _fail('音频不存在', 404)

        if not host_context:
            denied = _visible_check_fail(audio, 404)
            if denied:
                return denied

        file_path = audio.file_path
        if not file_path:
            return _fail('音频文件路径缺失', 404)

        # 网关代理模式：音频经服务器转发（服务器出流量），不返回预签名直连桶
        from shared.infrastructure.config import BaseConfig
        if BaseConfig.AUDIO_STREAM_VIA_GATEWAY:
            return _ok(data={'url': storage.build_download_url(file_path)})

        presigned_url = storage.get_url(
            file_path if file_path.startswith(('oss://', 'local://'))
            else storage.build_path('audios', file_path),
            expires=3600,
        )
        if presigned_url:
            return _ok(data={'url': presigned_url})
        # 本地降级模式：网关 /download 路由承载字节流回退（INT-146 缺陷4）
        return _ok(data={'url': storage.build_download_url(file_path)})

    def handle_stream_audio_by_path(self, query: StreamAudioByPathQuery) -> Dict[str, Any]:
        oss_key = query.data.get('path')
        if not oss_key:
            return _fail('未提供路径')

        # 安全检查：仅允许音频文件扩展名
        import os
        ext = os.path.splitext(oss_key)[1].lower().replace('.', '')
        if ext:
            allowed_exts = {'wav', 'mp3', 'flac', 'aac', 'ogg', 'm4a', 'wma', 'opus'}
            if ext not in allowed_exts:
                return _fail('不支持的文件类型', 403)

        # 路径安全检查：防止路径遍历攻击
        # 简化为单一 STATIC_BASE_PATH 校验，用 os.path.realpath 解析符号链接
        if os.path.isabs(oss_key):
            from audio_service.config.config import Config
            static_base = getattr(Config, 'STATIC_BASE_PATH', '')

            normalized_path = os.path.realpath(oss_key)
            if static_base:
                real_base = os.path.realpath(static_base)
                if not (normalized_path == real_base or normalized_path.startswith(real_base + os.sep)):
                    return _fail('路径不在允许的目录范围内', 403)

        # INT-564：路径式流访问叠加可见性校验——按存储路径反查音频，命中且
        # 私有非 owner 返回 404；未命中（派生/缓存路径形态、测试替身仓储未
        # 实现反查）维持原放行语义
        audio = None
        lookup = getattr(self.repo, 'get_audio_by_file_path', None)
        if lookup is not None:
            audio = lookup(oss_key)
        if audio is not None:
            denied = _visible_check_fail(audio, 404)
            if denied:
                return denied

        # 网关代理模式：音频经服务器转发（服务器出流量），不返回预签名直连桶
        from shared.infrastructure.config import BaseConfig
        if BaseConfig.AUDIO_STREAM_VIA_GATEWAY:
            return _ok(data={'url': storage.build_download_url(oss_key)})

        try:
            # 无 scheme 的逻辑 key 默认挂在 audios 分类下（与 handle_stream_audio 一致），
            # 否则 _parse_path 会把 key 首段误判为 category 导致 404
            presigned_url = storage.get_url(
                oss_key if oss_key.startswith(('oss://', 'local://'))
                else storage.build_path('audios', oss_key),
                expires=3600,
            )
            if presigned_url:
                return _ok(data={'url': presigned_url})
            # 本地降级模式（get_url 返回 None）：与 handle_stream_audio 同一回退口径
            return _ok(data={'url': storage.build_download_url(oss_key)})
        except Exception as e:
            logger.error(f"stream_by_path 获取存储 URL 失败: {e}, key={oss_key}")
            return _fail(f'获取音频失败: {e}', 404)

    def handle_get_audio_algorithms(self, query: GetAudioAlgorithmsQuery) -> Dict[str, Any]:
        audio = self.repo.get_audio(query.audio_id)
        if not audio:
            return _fail('音频不存在', 404)
        denied = _visible_check_fail(audio, 404)
        if denied:
            return denied

        relations = self.repo.get_audio_algorithm_relations(query.audio_id)
        result = []
        for r in relations:
            result.append({
                'algorithm_type': r.algorithm_type,
                'is_primary': r.is_primary,
                'weight': r.weight,
                'params': r.params,
            })
        return _ok(data=result)

    def handle_get_folder_tree(self, query: GetAudioFolderTreeQuery) -> Dict[str, Any]:
        from audio_service.config.config import Config

        audios = self.repo.collect_folder_files(query.data)
        audio_storage_path = getattr(Config, 'AUDIO_STORAGE_PATH', '')
        base_normalized = (audio_storage_path or '').replace(chr(92), '/').rstrip('/')
        parent_path = query.data.get('parent_path', '')
        depth = query.data.get('depth', 1)

        result = self._build_folder_structure(audios, base_normalized, parent_path, depth)
        return _ok(data=result)

    def handle_analyze_audio_features(self, query: AnalyzeAudioFeaturesQuery) -> Dict[str, Any]:
        from audio_service.application.services.audio_analysis_service import audio_analysis_service
        return audio_analysis_service.analyze_features(query.audio_id)

    def handle_assess_audio_quality(self, query: AssessAudioQualityQuery) -> Dict[str, Any]:
        from audio_service.application.services.audio_analysis_service import audio_analysis_service
        return audio_analysis_service.assess_quality(query.audio_id)

    @staticmethod
    def _build_folder_structure(audios, base_normalized, parent_path, depth):
        def get_folder_key(file_path):
            normalized = file_path.replace(chr(92), '/') if file_path else ''
            parts = [p for p in normalized.split('/') if p]
            if base_normalized and normalized.startswith(base_normalized + '/'):
                relative = normalized[len(base_normalized) + 1:]
                rel_parts = [p for p in relative.split('/') if p]
                return rel_parts[:-1] if len(rel_parts) > 1 else []
            last_audio_idx = -1
            for idx, p in enumerate(parts):
                if p in ('audios', 'audio'):
                    last_audio_idx = idx
            if last_audio_idx >= 0:
                parts = parts[last_audio_idx + 1:]
                return parts[:-1] if len(parts) > 1 else []
            if parts and len(parts[0]) == 2 and parts[0][1] == ':':
                parts = parts[1:]
            skip_segments = {'static', 'S2TT', 'auto_test', 'ver8', '202604231600', 'Intelligent-Audio-TEST'}
            while parts and parts[0] in skip_segments:
                parts = parts[1:]
            return parts[:-1] if len(parts) > 1 else []

        def make_file_item(audio):
            return {
                'id': audio.id,
                'name': audio.name,
                'filename': audio.original_filename or audio.name,
                'format': audio.format,
                'duration': audio.duration,
                'size': audio.size,
                'audio_type': audio.audio_type,
                'created_at': audio.created_at.isoformat() if audio.created_at else None,
            }

        folder_map = {}
        root_files = []
        subfolder_parents = set()

        for audio in audios:
            folder_parts = get_folder_key(audio.file_path)
            if not folder_parts:
                root_files.append(make_file_item(audio))
                continue
            current_path = ''
            for i, part in enumerate(folder_parts):
                parent = current_path
                current_path = f'{current_path}/{part}' if current_path else part
                if current_path not in folder_map:
                    folder_map[current_path] = {
                        'name': part, 'path': current_path, 'parent': parent,
                        'depth': i + 1, 'count': 0, 'file_count': 0, 'files': []
                    }
                folder_map[current_path]['count'] += 1
                if parent:
                    subfolder_parents.add(parent)
                if i == len(folder_parts) - 1:
                    folder_map[current_path]['file_count'] += 1
                    if parent_path or depth > i + 1:
                        folder_map[current_path]['files'].append(make_file_item(audio))

        from collections import defaultdict
        children_map = defaultdict(list)
        for path_key, folder in folder_map.items():
            children_map[folder['parent']].append(path_key)

        def build_tree(parent_key=''):
            result = []
            for path_key in children_map.get(parent_key, []):
                folder = folder_map[path_key]
                children = build_tree(path_key)
                result.append({
                    'name': folder['name'], 'path': folder['path'],
                    'count': folder['count'], 'file_count': folder['file_count'],
                    'has_children': len(children) > 0 or folder['file_count'] > 0,
                    'files': folder['files'] if parent_path or depth > folder['depth'] else [],
                    'folders': children,
                })
            return sorted(result, key=lambda x: x['name'])

        tree = {
            'name': '音频文件', 'path': '', 'count': len(audios),
            'file_count': len(root_files),
            'has_children': len(folder_map) > 0 or len(root_files) > 0,
            'files': root_files if depth >= 1 else [],
            'folders': build_tree(),
        }

        folder_list = []
        for path_key in children_map.get('', []):
            folder = folder_map[path_key]
            folder_list.append({
                'name': folder['name'], 'path': folder['path'],
                'count': folder['count'], 'file_count': folder['file_count'],
                'has_children': path_key in subfolder_parents,
            })

        return {
            'tree': tree,
            'folders': sorted(folder_list, key=lambda x: x['name']),
            'total': len(audios),
            'folder_count': len(folder_map),
        }
