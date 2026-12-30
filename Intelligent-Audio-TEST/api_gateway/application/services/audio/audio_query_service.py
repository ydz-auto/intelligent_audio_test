import logging
import os
import re
from fastapi.responses import Response, StreamingResponse

from api_gateway.infrastructure.request_adapter import request
from api_gateway.utils.response import success_response, error_response, wrap_grpc_response
from api_gateway.schemas.audio import (
    AudioIdsData,
    AudioItem,
    AudioListData,
    AudioListStats,
    TagListData as AudioTagListData,
    AudioListQuery,
    AudioIdQuery,
    AudioStreamByPathQuery,
    AudioDownloadQuery,
    PlaybackHistoryItem,
    PlaybackHistoryListData,
    PlaybackHistoryQuery,
)
from api_gateway.infrastructure.acl import AudioAclRepositoryImpl

logger = logging.getLogger(__name__)

_audio_acl = AudioAclRepositoryImpl()

# 音频扩展名 → Content-Type（下载/回退字节流共用白名单，与 audio_service
# stream-by-path 校验口径一致，拒绝魔法字符串）
_AUDIO_EXT_CONTENT_TYPES = {
    'wav': 'audio/wav',
    'mp3': 'audio/mpeg',
    'flac': 'audio/flac',
    'aac': 'audio/aac',
    'ogg': 'audio/ogg',
    'm4a': 'audio/mp4',
    'wma': 'audio/x-ms-wma',
    'opus': 'audio/opus',
}


_NOT_FOUND_ERROR_CODES = frozenset({
    'NoSuchKey', 'NoSuchBucket', '404', 'NotFound',
})


def _is_storage_not_found_error(exc: Exception) -> bool:
    """判断存储异常是否属于「对象不存在」（SEC-05：应返回 404 而非 500）。

    仅认类型/结构化错误码（FileNotFoundError、S3 ClientError 的 Error.Code /
    HTTPStatusCode / 异常 code 属性 / 异常类型名），不再用「消息里含 404」
    之类宽泛文本兜底，避免无关异常被误判为 404。
    """
    if isinstance(exc, FileNotFoundError):
        return True
    response = getattr(exc, 'response', None)
    if isinstance(response, dict):
        err = response.get('Error') or {}
        if str(err.get('Code') or '') in _NOT_FOUND_ERROR_CODES:
            return True
        meta = response.get('ResponseMetadata') or {}
        if meta.get('HTTPStatusCode') == 404:
            return True
    for attr in ('code', 'error_code'):
        if str(getattr(exc, attr, '') or '') in _NOT_FOUND_ERROR_CODES:
            return True
    if type(exc).__name__ in ('NoSuchKey', 'NoSuchBucket', 'NotFound'):
        return True
    # 少数存储客户端把 S3 错误再包一层后只留消息：仅保留明确的 S3 缺键
    # 文案兜底，不匹配裸数字 404。
    text = str(exc).lower()
    return 'nosuchkey' in text or 'no such key' in text


def _iter_stream(stream, chunk_size: int = 64 * 1024, limit: int | None = None):
    """分块读取可读流（本地文件 / OSS StreamingBody 通用），供流式响应边读边发。

    limit 非空时最多输出 limit 字节（Range 206 响应只发请求区间）。
    """
    remaining = limit
    try:
        while remaining is None or remaining > 0:
            read_size = chunk_size if remaining is None else min(chunk_size, remaining)
            chunk = stream.read(read_size)
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk
    finally:
        close = getattr(stream, 'close', None)
        if close:
            try:
                close()
            except Exception:
                pass


def _parse_byte_range(range_header: str, size: int):
    """解析单段 Range（bytes=start-end / start- / -suffix）。

    返回 (start, end) 闭区间；语法非法返回 None（按无 Range 处理，回 200 全量）；
    可满足性由调用方按 size 再校验。多段 Range 只取第一段（浏览器 <audio> 均为单段）。
    """
    value = (range_header or '').strip()
    match = re.match(r'^bytes=(\d*)-(\d*)$', value.split(',')[0].strip(), re.IGNORECASE)
    if not match:
        return None
    start_raw, end_raw = match.groups()
    if not start_raw and not end_raw:
        return None
    if not start_raw:
        suffix = int(end_raw)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_raw)
        end = int(end_raw) if end_raw else size - 1
    if start >= size:
        return None
    end = min(end, size - 1)
    if end < start:
        return None
    return start, end


def _skip_stream(stream, count: int, chunk_size: int = 64 * 1024) -> None:
    """跳过不可 seek 流的前 count 字节（OSS StreamingBody 无 seek）。"""
    remaining = count
    while remaining > 0:
        chunk = stream.read(min(chunk_size, remaining))
        if not chunk:
            break
        remaining -= len(chunk)


def _parse_query_params(model_cls, multi_keys=()):
    """从 request.args 提取查询参数并通过 APIModel 校验。

    FastAPI 的 query_params.to_dict() 对同名重复参数只保留一个值，
    列表型参数（如 tags=a&tags=b）必须用 getlist 取全量，否则会被压成
    单值字符串，List 校验直接 422（INT-1525）。
    """
    args = request.args
    params = {k: v[0] if isinstance(v, list) else v for k, v in args.to_dict().items()}
    for key in multi_keys:
        values = args.getlist(key)
        if values:
            params[key] = values
    return model_cls.model_validate(params)


def _normalize_tags(tags):
    """tags 统一归一化为 audio_service 的 [{'name', 'mode'}] 口径（INT-1525）。

    入参兼容 str 与 {'name', 'mode'} dict 两种写法：str 按 and 处理，
    dict 保留 or/and 语义（mode 缺省按 and）。
    """
    normalized = []
    for tag in tags or []:
        if isinstance(tag, dict):
            name = tag.get('name')
            # audio_service 侧对 name 直接 .strip()，非字符串直接丢弃避免 500
            if isinstance(name, str) and name.strip():
                normalized.append({'name': name.strip(),
                                   'mode': tag.get('mode') or 'and'})
        elif isinstance(tag, str):
            name = tag.strip()
            if name:
                normalized.append({'name': name, 'mode': 'and'})
    return normalized


class AudioQueryService:
    # 获取所有可用的音频标签
    @staticmethod
    def get_all_tags():

        result = _audio_acl.get_all_tags()
        if result.get('success'):
            data = result.get('data') or {}
            items = data.get('items', [])
            # INT-297：列表信封统一（无分页语义：单页全量）
            return success_response(AudioTagListData(
                items=items,
                total=len(items),
                page=1,
                per_page=len(items) or 1,
                pages=1,
            ))
        return wrap_grpc_response(result, default_error_msg='获取标签失败')

    # 获取所有音频文件列表
    @staticmethod
    def _parse_list_query_params():
        # 支持分页和过滤
        # 优先从 body 获取参数（POST），其次从 query 获取（GET）
        if request.method == 'POST' and request.is_json:
            data = request.get_json() or {}
            query = AudioListQuery.model_validate(data)
        else:
            query = _parse_query_params(AudioListQuery, multi_keys=('tags',))

        tags_data = _normalize_tags(query.tags)

        return {
            'page': query.page,
            'per_page': query.per_page,
            'keyword': query.keyword,
            'format_': query.format,
            'audio_type': query.audio_type,
            'folder': query.folder,
            'sample_rate': query.sample_rate,
            'duration': query.duration,
            'tags_data': tags_data,
            'direction': query.direction,
            'algorithm_type': query.algorithm_type,
            # INT-2043：可见性筛选透传到 audio_service 过滤器（列表 / 全选 ID 同口径）
            'visibility': query.visibility,
        }

    @staticmethod
    def get_all():
        
        params = AudioQueryService._parse_list_query_params()
        result = _audio_acl.get_all(params)
        if result.get('success'):
            data = result.get('data') or {}
            items = data.get('items', [])
            # 将 dict 列表转换为 AudioItem schema
            audio_items = [AudioItem(**item) if isinstance(item, dict) else item for item in items]
            stats = data.get('stats') or {}
            return success_response(
                AudioListData(
                    items=audio_items,
                    total=data.get('total', 0),
                    page=data.get('page', params['page']),
                    per_page=data.get('per_page', params['per_page']),
                    pages=data.get('pages', 0),
                    stats=AudioListStats(
                        total_files=stats.get('total_files', 0),
                        total_size=stats.get('total_size', '0 B'),
                        total_duration=stats.get('total_duration', '0:00'),
                        today_uploads=stats.get('today_uploads', 0),
                    ),
                )
            )
        return wrap_grpc_response(result, default_error_msg='查询失败')

    # 获取单个音频文件详情
    @staticmethod
    def get_one(audio_id):
        result = _audio_acl.get_one(audio_id)
        if result.get('success'):
            data = result.get('data')
            if data:
                # INT-564：audio_bp 直连详情端点叠加 owner 校验（数据可见性
                # 设计文档 §四.4）——私有音频非 owner 按不存在处理（404）。
                # 宿主语境（用例 preview/playback、用例导出）走宿主端点经
                # gRPC 直连，不经过本边界，维持宿主优先只读豁免。
                from shared.infrastructure.visibility_filter import check_visible
                from api_gateway.application.services.visibility.visibility_service import (
                    VisibilityService,
                )
                uid, is_admin = VisibilityService.get_identity()
                if isinstance(data, dict):
                    try:
                        check_visible(
                            data.get('created_by_user_id'),
                            data.get('visibility') or 'shared',
                            uid,
                            is_admin,
                        )
                    except PermissionError:
                        return error_response('音频文件不存在', code=404, http_code=404)
                # INT-466：admin 访问私有音频详情落 PRIVATE_RESOURCE_ACCESS 审计（旁路）
                from api_gateway.application.services.visibility.visibility_audit import (
                    maybe_audit_private_detail,
                )
                maybe_audit_private_detail('audio', audio_id, data if isinstance(data, dict) else {})
                return success_response(AudioItem(**data) if isinstance(data, dict) else data)
            return success_response(None)
        return wrap_grpc_response(
            result,
            default_error_msg='音频文件不存在',
            error_code_mapping={404: ('音频文件不存在', 404)},
        )

    @staticmethod
    def get_by_ids():
        
        if not request.is_json:
            return error_response("请求必须是 JSON 格式")

        data = request.get_json() or {}
        audio_ids = data.get('ids', [])

        if not audio_ids:
            return success_response([])

        if not isinstance(audio_ids, list):
            return error_response("ids 必须是数组")

        result = _audio_acl.get_by_ids({'ids': audio_ids})
        if result.get('success'):
            data = result.get('data') or []
            audio_items = [AudioItem(**item) if isinstance(item, dict) else item for item in data]
            return success_response(audio_items)
        return wrap_grpc_response(result, default_error_msg='查询失败')

    # 按 MD5 批量查询音频（用于批量更新标注时匹配）
    @staticmethod
    def get_by_md5():
        
        if not request.is_json:
            return error_response("请求必须是 JSON 格式")

        data = request.get_json() or {}
        md5_list = data.get('md5_list', [])

        if not md5_list:
            return success_response({})

        if not isinstance(md5_list, list):
            return error_response("md5_list 必须是数组")

        result = _audio_acl.get_by_md5({'md5_list': md5_list})
        if result.get('success'):
            return success_response(result.get('data') or {})
        return wrap_grpc_response(result, default_error_msg='查询失败')

    # 获取所有音频ID列表（用于全选功能）
    @staticmethod
    def _parse_id_query_params():
        # 优先从 body 获取参数（POST），其次从 query 获取（GET）
        if request.method == 'POST' and request.is_json:
            data = request.get_json() or {}
            query = AudioIdQuery.model_validate(data)
        else:
            query = _parse_query_params(AudioIdQuery, multi_keys=('tags',))

        tags_data = _normalize_tags(query.tags)

        return {
            'keyword': query.keyword,
            'format_': query.format,
            'audio_type': query.audio_type,
            'sample_rate': query.sample_rate,
            'duration': query.duration,
            'tags_data': tags_data,
            'direction': query.direction,
            'algorithm_type': query.algorithm_type,
            # INT-2043：可见性筛选透传到 audio_service 过滤器（列表 / 全选 ID 同口径）
            'visibility': query.visibility,
        }

    @staticmethod
    def get_all_ids():
        
        params = AudioQueryService._parse_id_query_params()
        result = _audio_acl.get_all_ids(params)
        if result.get('success'):
            data = result.get('data') or {}
            ids = data.get('ids', [])
            return success_response(AudioIdsData(ids=ids, total=len(ids)))
        return wrap_grpc_response(result, default_error_msg='查询失败')

    # 音频流式播放 (支持 Range 请求)
    @staticmethod
    def stream(audio_id):

        result = _audio_acl.stream_audio(audio_id, {})
        if result.get('success'):
            data = result.get('data') or {}
            url = data.get('url')
            if url:
                return {"url": url}
        return wrap_grpc_response(
            result,
            default_error_msg='音频不存在',
            error_code_mapping={404: ('音频不存在', 404)},
        )

    @staticmethod
    def stream_by_path():
        """通过 OSS key 获取预签名 URL 播放音频"""

        query = _parse_query_params(AudioStreamByPathQuery)
        if not query.path:
            return error_response("未提供路径", 400)

        result = _audio_acl.stream_audio_by_path({'path': query.path})
        if result.get('success'):
            data = result.get('data') or {}
            url = data.get('url')
            if url:
                return {"url": url}
        return wrap_grpc_response(
            result,
            default_error_msg='获取音频失败',
            error_code_mapping={404: ('获取音频失败', 404)},
        )

    # 本地存储降级模式的音频字节流下载（stream 预签名 URL 的回退地址，
    # INT-146 缺陷4：本地模式 get_url 返回 None，网关须补此路由承载回退）
    @staticmethod
    def download():
        query = _parse_query_params(AudioDownloadQuery)
        if not query.path:
            return error_response("未提供路径", 400)

        from shared.infrastructure.config import BaseConfig
        from api_gateway.config.config import Config

        oss_key = query.path
        # 扩展名白名单校验（与 stream-by-path 口径一致）
        ext = os.path.splitext(oss_key)[1].lower().lstrip('.')
        if ext not in _AUDIO_EXT_CONTENT_TYPES:
            return error_response("不支持的文件类型", code=403, http_code=403)

        # 路径安全：拒绝目录穿越段
        if '..' in oss_key.replace(chr(92), '/').split('/'):
            return error_response("路径不合法", code=403, http_code=403)

        # INT-564：下载为 audio_bp 直连读路径，私有音频非 owner → 404。
        # 复用 stream-by-path 的路径反查 + 可见性校验（命中私有非 owner 404）；
        # 本地降级模式仅服务 stream 校验后发出的回退 URL，此处为纵深防御。
        # gRPC 不可达（code=400）回落原字节流路径，保持既有下载行为。
        pre = _audio_acl.stream_audio_by_path({'path': oss_key})
        if not pre.get('success') and pre.get('code') == 404:
            return error_response("音频文件不存在", code=404, http_code=404)

        if os.path.isabs(oss_key):
            # 绝对路径仅允许音频存储目录（上传合并输出）与本地降级存储根目录
            allowed_bases = []
            for base in (
                getattr(Config, 'AUDIO_STORAGE_PATH', ''),
                BaseConfig.STORAGE_LOCAL_ROOT,
            ):
                if base:
                    allowed_bases.append(os.path.realpath(base))
            normalized_path = os.path.realpath(oss_key)
            if not any(
                normalized_path == base or normalized_path.startswith(base + os.sep)
                for base in allowed_bases
            ):
                return error_response("路径不在允许的目录范围内", code=403, http_code=403)
            if not os.path.isfile(normalized_path):
                return error_response("音频文件不存在", code=404, http_code=404)
            stream = open(normalized_path, 'rb')
        else:
            # 逻辑 key（local:// 或 oss:// 或裸 key）：走统一存储抽象取流，
            # OSS 失败自动回退本地降级副本
            from shared.infrastructure.storage import storage
            try:
                stream = storage.load_stream(
                    oss_key if oss_key.startswith(('oss://', 'local://'))
                    else storage.build_path('audios', oss_key))
            except FileNotFoundError:
                return error_response("音频文件不存在", code=404, http_code=404)
            except Exception as e:
                if _is_storage_not_found_error(e):
                    return error_response("音频文件不存在", code=404,
                                          http_code=404)
                logger.error("audio download 读取存储失败: %s, key=%s", e, oss_key)
                return error_response("读取音频失败", code=500, http_code=500)

        # 流式响应：边读边转发（浏览器 <audio> 边缓存边播），不整包读入内存；
        # 回填 Content-Length 让播放器拿到总时长/可拖动进度条。
        from shared.infrastructure.storage import storage
        if os.path.isabs(oss_key):
            size = None
            try:
                size = os.path.getsize(normalized_path)
            except OSError:
                pass
        else:
            storage_path = (oss_key if oss_key.startswith(('oss://', 'local://'))
                            else storage.build_path('audios', oss_key))
            size = storage.get_size(storage_path)
        headers = {'Cache-Control': 'private, max-age=0', 'Accept-Ranges': 'bytes'}
        if size:
            headers['Content-Length'] = str(size)

        # Range 支持（206）：<audio>/<video> 拖动进度条时浏览器发 Range 请求，
        # 服务端不回 206 会被判定为不可 seek（进度条拖不动/回跳），
        # 故按请求区间回 206 + Content-Range，只发该段字节。
        range_header = request.headers.get('range') or request.headers.get('Range')
        if range_header and size:
            byte_range = _parse_byte_range(range_header, size)
            if byte_range is None:
                # 起点超出文件大小 → 416；其余非法写法按 RFC 忽略，回 200 全量
                start_match = re.match(
                    r'^bytes=(\d+)-', range_header.strip(), re.IGNORECASE
                )
                if start_match and int(start_match.group(1)) >= size:
                    return Response(
                        status_code=416,
                        headers={
                            'Content-Range': f'bytes */{size}',
                            'Accept-Ranges': 'bytes',
                        },
                    )
            else:
                start, end = byte_range
                length = end - start + 1
                seek = getattr(stream, 'seek', None)
                if callable(seek):
                    try:
                        stream.seek(start)
                    except Exception:
                        stream.seek(0)
                        _skip_stream(stream, start)
                else:
                    _skip_stream(stream, start)
                headers['Content-Range'] = f'bytes {start}-{end}/{size}'
                headers['Content-Length'] = str(length)
                return StreamingResponse(
                    _iter_stream(stream, limit=length),
                    status_code=206,
                    media_type=_AUDIO_EXT_CONTENT_TYPES[ext],
                    headers=headers,
                )

        return StreamingResponse(
            _iter_stream(stream),
            media_type=_AUDIO_EXT_CONTENT_TYPES[ext],
            headers=headers,
        )

    # 获取音频关联的算法
    @staticmethod
    def get_audio_algorithms(audio_id):
        
        result = _audio_acl.get_audio_algorithms(audio_id)
        if result.get('success'):
            return success_response(result.get('data'))
        return wrap_grpc_response(
            result,
            default_error_msg='查询失败',
            error_code_mapping={404: ('查询失败', 404)},
        )

    @staticmethod
    def get_folder_tree():
        """获取音频文件夹树结构（支持筛选、懒加载）"""
        
        data = request.get_json() or {}

        keyword = data.get('keyword')
        audio_type = data.get('audio_type')
        format_ = data.get('format')
        sample_rate = data.get('sample_rate')
        duration = data.get('duration')
        tags_data = data.get('tags', [])
        direction = data.get('direction')
        algorithm_type = data.get('algorithm_type')
        parent_path = data.get('parent_path', '')
        depth = data.get('depth', 1)

        params = {
            'keyword': keyword,
            'audio_type': audio_type,
            'format_': format_,
            'sample_rate': sample_rate,
            'duration': duration,
            'tags_data': tags_data,
            'direction': direction,
            'algorithm_type': algorithm_type,
            'parent_path': parent_path,
            'depth': depth,
        }

        result = _audio_acl.get_folder_tree(params)
        if result.get('success'):
            return success_response(result.get('data'))
        return wrap_grpc_response(result, default_error_msg='查询失败')

    # 分页查询音频播放历史（INT-782#2）
    @staticmethod
    def get_playback_history(audio_id):
        """获取指定音频的播放历史（分页，播放时间倒序）。"""
        try:
            query = _parse_query_params(PlaybackHistoryQuery)
            params = query.model_dump(exclude_none=True)
        except Exception:
            params = {'page': 1, 'per_page': 10}

        result = _audio_acl.get_playback_history(audio_id, params)
        if result.get('success'):
            data = result.get('data') or {}
            items = data.get('items', [])
            history_items = [
                PlaybackHistoryItem(**item) if isinstance(item, dict) else item
                for item in items
            ]
            return success_response(
                PlaybackHistoryListData(
                    items=history_items,
                    total=data.get('total', 0),
                    page=data.get('page', params.get('page', 1)),
                    per_page=data.get('per_page', params.get('per_page', 10)),
                    pages=data.get('pages', 0),
                )
            )
        return wrap_grpc_response(
            result,
            default_error_msg='查询播放历史失败',
            error_code_mapping={404: ('音频不存在', 404)},
        )
