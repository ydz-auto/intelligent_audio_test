# -*- coding: utf-8 -*-
"""
统一存储抽象层 — 对应用层屏蔽 OSS / 本地磁盘差异。

设计目标：
  1. 应用层只调用 storage.save_file / load_file 等语义化方法，
     不感知文件最终落在 OSS 还是本地磁盘。
  2. OSS 可用时优先写 OSS；OSS 不可用时自动降级到本地磁盘
     （STORAGE_FALLBACK_ENABLED=True 时）。
  3. file_path 字段带 scheme 前缀（oss:// 或 local://），读取时自动
     路由到对应后端；历史数据无前缀时默认按 OSS 处理。

典型用法：
    from shared.infrastructure.storage import storage

    # 保存
    path = storage.save_file('/tmp/audio.wav', 'audios',
                             'task_1/case_2/dev_3/audio.wav')
    # path = 'oss://audios/task_1/case_2/dev_3/audio.wav'

    # 读取
    local_path = storage.load_file(path)         # 下载到本地临时文件
    data = storage.load_bytes(path)              # 读取为 bytes

    # 预签名 URL（仅 OSS 模式有意义，本地降级时返回 None）
    url = storage.get_url(path)

    # 删除
    storage.delete(path)

    # 直接保存 bytes
    path = storage.save_bytes(b'...', 'case_result', 'task_1/summary.json',
                              content_type='application/json')
"""

import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Optional, BinaryIO

from shared.infrastructure.config import BaseConfig
from shared.utils.log_handler import log_not_emit

# scheme 前缀
_SCHEME_OSS = 'oss://'
_SCHEME_LOCAL = 'local://'


def _oss_fallback_forbidden() -> bool:
    """执行机（AUDIO_ROLE=agent）禁止直连 OSS：文件必须经服务器网关取流。"""
    return (os.environ.get('AUDIO_ROLE') or '').strip().lower() == 'agent'

_MODULE_NAME = 'storage'

# OSS 失败告警限频窗（INT-84）：同操作原因 5 分钟内最多 1 条 WARNING，
# OSS 异常期间不再每次访问都刷屏（自愈后新失败重新告警）
_OSS_WARN_SUPPRESS_SECONDS = 300
_oss_warn_state: dict = {}
_oss_warn_lock = threading.Lock()


def _warn_oss_throttled(message: str, category: str) -> None:
    """OSS 失败告警限频：按操作原因（消息冒号前段）抑制窗口内重复 WARNING。"""
    reason = message.split(':')[0].strip()
    now = time.monotonic()
    with _oss_warn_lock:
        last = _oss_warn_state.get(reason)
        if last is not None and (now - last) < _OSS_WARN_SUPPRESS_SECONDS:
            log_not_emit('DEBUG', _MODULE_NAME, f'{message}（限频窗口内，仅记录 DEBUG）',
                         category=category)
            return
        _oss_warn_state[reason] = now
    log_not_emit('WARNING', _MODULE_NAME, message, category=category)


class StorageUnavailableError(RuntimeError):
    """存储不可用（INT-1805）。

    调用方以 ``allow_fallback=False`` 要求「要么进 OSS，要么报错」时抛出：
    OSS 不可用、OSS 读写失败、或读取到本地降级路径（local://）都归一为本异常，
    严禁静默落本地盘 / 从本地降级副本读回。外置对象（如 raw 原始报文）的本地
    副本随容器重建即丢，故这类调用方必须走本异常而不是降级。
    """


class Storage:
    """统一存储抽象（单例）。

    所有方法均幂等，线程安全。
    OSS 不可用时自动降级到本地磁盘存储（可通过配置关闭）；
    各读写方法另带 allow_fallback 参数，供调用方按需禁止本地降级。
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._oss_client = None
                    cls._oss_checked = False
                    cls._oss_ok = False
        return cls._instance

    # ---- OSS 客户端管理 ----

    @property
    def _oss(self):
        """延迟加载 OSSClient 单例"""
        if self._oss_client is None:
            from shared.clients.oss_client import OSSClient
            self._oss_client = OSSClient()
        return self._oss_client

    def _oss_available(self) -> bool:
        """探测 OSS 是否可用。

        首次探测后缓存结果；探测失败后每隔一段时间重试
        （避免 OSS 恢复后一直走本地降级）。
        """
        if self._oss_checked and self._oss_ok:
            return True
        try:
            ok = self._oss.is_available()
        except Exception:
            ok = False
        self._oss_ok = ok
        # _oss_checked 仅在首次有意义；失败后允许下次重新探测
        if ok:
            self._oss_checked = True
        return ok

    def _local_backend(self) -> bool:
        """STORAGE_BACKEND=local：只落本地磁盘，不探测/不访问任何 S3 兼容存储。"""
        return getattr(BaseConfig, 'STORAGE_BACKEND', 'auto') == 'local'

    def _use_oss(self) -> bool:
        """决定本次操作是否走 OSS。"""
        if self._local_backend():
            return False
        if not BaseConfig.STORAGE_FALLBACK_ENABLED:
            # 未开启降级：强制走 OSS（不可用则由调用方处理异常）
            return True
        return self._oss_available()

    # ---- 本地降级存储路径 ----

    def _local_path(self, category: str, key: str) -> str:
        """构建本地降级存储的完整路径：{STORAGE_LOCAL_ROOT}/{category}/{key}"""
        return os.path.join(BaseConfig.STORAGE_LOCAL_ROOT, category, key)

    # ---- 执行产物：本地冷存（2026-11-28 裁定） ----

    @staticmethod
    def _dual_write_categories() -> set:
        """双写 category 集合（配置化，逗号分隔，大小写不敏感）。"""
        raw = getattr(BaseConfig, 'RESULT_DUAL_WRITE_CATEGORIES', '') or ''
        return {part.strip().lower() for part in raw.split(',') if part.strip()}

    def _is_dual_write(self, category: str) -> bool:
        """该 category 是否走「本地冷存 + 对象存储热存」双写。"""
        return (
            bool(getattr(BaseConfig, 'RESULT_DUAL_WRITE_ENABLED', False))
            and (category or '').strip().lower() in self._dual_write_categories()
        )

    def _cold_remote_enabled(self, category: str) -> bool:
        """读侧是否允许向执行器回源冷存。

        读必须与写侧开关解耦：RESULT_DUAL_WRITE_ENABLED=False 只表示本节点不再
        双写，不能因此读不到执行机已写入的冷存副本。
        """
        return (category or '').strip().lower() in self._dual_write_categories()

    def _cold_root(self) -> str:
        """执行机本地冷存根（各节点各自独立，不假设共享路径）。"""
        explicit = (os.environ.get('RESULT_LOCAL_ROOT') or '').strip()
        if explicit:
            return explicit
        # 未显式配置时跟随当前 STORAGE_LOCAL_ROOT（测试可动态替换且不污染仓库）
        return BaseConfig.STORAGE_LOCAL_ROOT

    def _cold_path(self, category: str, key: str) -> str:
        return os.path.join(self._cold_root(), category, key)

    @staticmethod
    def _atomic_replace(tmp_path: str, dst: str) -> None:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.replace(tmp_path, dst)

    def _write_cold_file(self, local_path: str, category: str, key: str) -> bool:
        """本地冷存副本（原子写）；失败只告警，不阻断主流程。"""
        dst = self._cold_path(category, key)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = f'{dst}.tmp-{os.getpid()}'
            shutil.copy2(local_path, tmp)
            self._atomic_replace(tmp, dst)
            return True
        except Exception as e:
            _warn_oss_throttled(
                f'cold copy failed (local file): {e}', category=category)
            return False

    def _write_cold_bytes(self, data: bytes, category: str, key: str) -> bool:
        dst = self._cold_path(category, key)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = f'{dst}.tmp-{os.getpid()}'
            with open(tmp, 'wb') as f:
                f.write(data)
            self._atomic_replace(tmp, dst)
            return True
        except Exception as e:
            _warn_oss_throttled(
                f'cold copy failed (bytes): {e}', category=category)
            return False

    def _read_cold_bytes(self, category: str, key: str) -> Optional[bytes]:
        """读本地冷存副本；本机没有时经执行器接口回源。"""
        path = self._cold_path(category, key)
        if os.path.isfile(path):
            with open(path, 'rb') as f:
                return f.read()
        if not self._cold_remote_enabled(category):
            return None
        try:
            from shared.clients.artifact_client import read_artifact_bytes
            return read_artifact_bytes(category, key)
        except Exception as e:
            log_not_emit('DEBUG', _MODULE_NAME,
                         f'cold read via artifact service failed: {e}',
                         category=category)
            return None

    def _stat_cold(self, category: str, key: str) -> Optional[dict]:
        """冷存条目元数据 {sizeBytes,lastModified}；本机没有时问执行器。"""
        path = self._cold_path(category, key)
        if os.path.isfile(path):
            try:
                st = os.stat(path)
                return {
                    'sizeBytes': st.st_size,
                    'lastModified': datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                }
            except OSError:
                return None
        if not self._cold_remote_enabled(category):
            return None
        try:
            from shared.clients.artifact_client import stat_artifact
            return stat_artifact(category, key)
        except Exception as e:
            log_not_emit('DEBUG', _MODULE_NAME,
                         f'cold stat via artifact service failed: {e}',
                         category=category)
            return None

    # ---- 本地持久缓存路径 ----

    def _cache_root(self) -> str:
        """本地持久缓存根目录。

        缓存复用「本地静态资源根」的目录布局（{root}/{category}/{key}），
        与历史落盘文件（如 D:/00_code/static/audios/**）同构，可直接命中；
        需要单独指定时用 STORAGE_LOCAL_CACHE_ROOT 覆盖。
        """
        return (os.environ.get('STORAGE_LOCAL_CACHE_ROOT')
                or BaseConfig.LOCAL_STORAGE_ROOT)

    def _cache_path(self, category: str, key: str) -> str:
        """构建本地持久缓存的完整路径：{缓存根}/{category}/{key}"""
        return os.path.join(self._cache_root(), category, key)

    # ---- scheme 解析 ----

    @staticmethod
    def _parse_path(path: str):
        """解析 file_path，返回 (scheme, category, key)。

        scheme: 'oss' | 'local' | ''（无前缀，默认 oss）
        历史数据无前缀时，按 OSS 处理，category 从 key 第一段推断。
        """
        if not path:
            return '', '', ''
        if path.startswith(_SCHEME_OSS):
            rest = path[len(_SCHEME_OSS):]
            parts = rest.split('/', 1)
            category = parts[0] if parts else ''
            key = parts[1] if len(parts) > 1 else ''
            return 'oss', category, key
        if path.startswith(_SCHEME_LOCAL):
            rest = path[len(_SCHEME_LOCAL):]
            parts = rest.split('/', 1)
            category = parts[0] if parts else ''
            key = parts[1] if len(parts) > 1 else ''
            return 'local', category, key
        # 无前缀的历史数据：默认 OSS，category 从 key 首段推断
        # Windows 绝对路径（盘符:/...）：整路径作 key、类目固定 audios
        # （模拟生产库热备恢复后 file_path 存的是绝对路径；OSS 对象键为 {prefix}/audios/{绝对路径}）
        if re.match(r'^[A-Za-z]:[/\\]', path):
            return 'oss', 'audios', path
        parts = path.split('/', 1)
        category = parts[0] if parts else ''
        key = parts[1] if len(parts) > 1 else ''
        return 'oss', category, key

    # ---- 公开 API：保存 ----

    def save_file(self, local_path: str, category: str, key: str,
                  allow_fallback: bool = True) -> str:
        """保存本地文件到存储，返回带 scheme 前缀的 path。

        OSS 可用 → 上传到 OSS，返回 'oss://{category}/{key}'
        OSS 不可用 → 复制到本地降级目录，返回 'local://{category}/{key}'
        allow_fallback=False → OSS 不可用 / 上传失败抛 StorageUnavailableError，
        不写本地降级目录
        """
        # allow_fallback=False 的调用方明确要求「只进 OSS」（如原始报文外置），
        # 不写本地冷副本（INT-1805 语义优先）
        dual = allow_fallback and self._is_dual_write(category)
        if dual:
            self._write_cold_file(local_path, category, key)
        try:
            if self._use_oss():
                self._oss.upload_file(local_path, category, key)
                return f'{_SCHEME_OSS}{category}/{key}'
            if not allow_fallback and not self._local_backend():
                raise StorageUnavailableError(
                    f'OSS 不可用，且调用方禁止本地降级: save_file {category}/{key}')
        except StorageUnavailableError:
            raise
        except Exception as e:
            _warn_oss_throttled(
                f'save_file OSS failed, fallback to local: {e}',
                category=category)
            if not allow_fallback:
                raise StorageUnavailableError(
                    f'OSS 上传失败，且调用方禁止本地降级: '
                    f'save_file {category}/{key}: {e}') from e
            if not BaseConfig.STORAGE_FALLBACK_ENABLED:
                raise
        # 降级到本地
        dst = self._local_path(category, key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(local_path, dst)
        return f'{_SCHEME_LOCAL}{category}/{key}'

    def save_bytes(self, data: bytes, category: str, key: str,
                   content_type: Optional[str] = None,
                   allow_fallback: bool = True,
                   dual: Optional[bool] = None) -> str:
        """保存字节数据到存储，返回带 scheme 前缀的 path。

        allow_fallback=False → OSS 不可用 / 上传失败抛 StorageUnavailableError，
        不写本地降级目录、不返回 local://

        dual=None 按 RESULT_DUAL_WRITE_CATEGORIES 判定；显式 True/False 则强制
        该次写入是否做「本地冷存 + OSS 热存」双写（用于少量不在类别清单、但
        明确要求冷存的产物，如会话时间轴音频）。
        """
        dual_write = (self._is_dual_write(category) if dual is None
                      else bool(dual))
        # 显式 dual=True 的产物（如原始报文）即使 allow_fallback=False 也留本地
        # 冷存镜像：冷存只是 OSS 之外的持久副本，失败方向不变（OSS 不可用仍抛错、
        # 不返回 local://）。
        if dual_write and (allow_fallback or dual is True):
            self._write_cold_bytes(data, category, key)
        try:
            if self._use_oss():
                self._oss.upload_bytes(data, category, key,
                                       content_type=content_type)
                return f'{_SCHEME_OSS}{category}/{key}'
            if not allow_fallback and not self._local_backend():
                raise StorageUnavailableError(
                    f'OSS 不可用，且调用方禁止本地降级: save_bytes {category}/{key}')
        except StorageUnavailableError:
            raise
        except Exception as e:
            _warn_oss_throttled(
                f'save_bytes OSS failed, fallback to local: {e}',
                category=category)
            if not allow_fallback:
                raise StorageUnavailableError(
                    f'OSS 上传失败，且调用方禁止本地降级: '
                    f'save_bytes {category}/{key}: {e}') from e
            if not BaseConfig.STORAGE_FALLBACK_ENABLED:
                raise
        # 降级到本地
        dst = self._local_path(category, key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, 'wb') as f:
            f.write(data)
        return f'{_SCHEME_LOCAL}{category}/{key}'

    def save_local_bytes(self, data: bytes, category: str, key: str) -> str:
        """只写执行机本地冷存，不写 OSS，返回 local:// 路径。

        用于体积大、仅用于本机排障的产物（如 Realtime 逐轮明细 + 原始帧）。
        失败向上抛，由调用方决定是否阻断。
        """
        dst = self._cold_path(category, key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = f'{dst}.tmp-{os.getpid()}'
        with open(tmp, 'wb') as f:
            f.write(data)
        self._atomic_replace(tmp, dst)
        return f'{_SCHEME_LOCAL}{category}/{key}'

    def save_stream(self, stream: BinaryIO, category: str, key: str,
                    content_type: Optional[str] = None,
                    allow_fallback: bool = True) -> str:
        """保存文件流到存储，返回带 scheme 前缀的 path。

        allow_fallback=False → OSS 不可用 / 上传失败抛 StorageUnavailableError，
        不写本地降级目录
        """
        dual = allow_fallback and self._is_dual_write(category)
        tmp_path = None
        try:
            if dual:
                # 双写需要两份副本：先落临时文件，再分别写冷存与 OSS
                fd, tmp_path = tempfile.mkstemp(
                    suffix=os.path.splitext(key)[-1] or '.tmp')
                os.close(fd)
                with open(tmp_path, 'wb') as f:
                    shutil.copyfileobj(stream, f)
                self._write_cold_file(tmp_path, category, key)
            try:
                if self._use_oss():
                    if tmp_path:
                        self._oss.upload_file(tmp_path, category, key)
                    else:
                        self._oss.upload_stream(stream, category, key,
                                                content_type=content_type)
                    return f'{_SCHEME_OSS}{category}/{key}'
                if not allow_fallback and not self._local_backend():
                    raise StorageUnavailableError(
                        f'OSS 不可用，且调用方禁止本地降级: save_stream {category}/{key}')
            except StorageUnavailableError:
                raise
            except Exception as e:
                _warn_oss_throttled(
                    f'save_stream OSS failed, fallback to local: {e}',
                    category=category)
                if not allow_fallback:
                    raise StorageUnavailableError(
                        f'OSS 上传失败，且调用方禁止本地降级: '
                        f'save_stream {category}/{key}: {e}') from e
                if not BaseConfig.STORAGE_FALLBACK_ENABLED:
                    raise
            # 降级到本地
            dst = self._local_path(category, key)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if tmp_path:
                shutil.copy2(tmp_path, dst)
            else:
                with open(dst, 'wb') as f:
                    shutil.copyfileobj(stream, f)
            return f'{_SCHEME_LOCAL}{category}/{key}'
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    # ---- 公开 API：读取 ----

    def _server_fetch_base(self) -> str:
        return (os.environ.get('STORAGE_SERVER_FETCH_URL') or '').rstrip('/')

    def _local_cache_enabled(self) -> bool:
        return (os.environ.get('STORAGE_LOCAL_CACHE_ENABLED') or '').strip().lower() in (
            '1', 'true', 'yes', 'on')

    def _local_cache_write_enabled(self) -> bool:
        return (os.environ.get('STORAGE_LOCAL_CACHE_WRITE') or '').strip().lower() in (
            '1', 'true', 'yes', 'on')

    def _write_local_cache(self, category: str, key: str, data: bytes) -> None:
        if not self._local_cache_write_enabled():
            return
        path = self._cache_path(category, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.tmp-{os.getpid()}'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)

    def _fetch_bytes_via_server(self, category: str, key: str) -> Optional[bytes]:
        """经服务器网关取音频字节（COS 由服务器读取，本机只走 Tailscale）。

        未配置 STORAGE_SERVER_FETCH_URL 时返回 None；HTTP 失败抛异常，由调用方
        回落到直连 OSS，避免代理故障导致播放不可用。

        网关对取流端点做鉴权（AUTH_MODE=dev/prod）：优先用
        STORAGE_SERVER_FETCH_TOKEN（长效 access token）；未配置时改用绑定对象
        路径的短效媒体签名 token（各服务共享 MEDIA_TOKEN_SECRET），执行机因此
        无需持有网关登录凭据即可取流。
        """
        base = self._server_fetch_base()
        if not base:
            return None
        object_path = f'oss://{category}/{key}'
        params = {'path': object_path}
        headers = {}
        token = os.environ.get('STORAGE_SERVER_FETCH_TOKEN', '')
        if token:
            headers['Authorization'] = f'Bearer {token}'
        else:
            from shared.infrastructure.media_token import sign_media_token
            params['token'] = sign_media_token(object_path)
        query = urllib.parse.urlencode(params)
        req = urllib.request.Request(
            f'{base}/api/v1/audios/download?{query}', headers=headers)
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read()

    def load_file(self, path: str, local_path: Optional[str] = None,
                  allow_fallback: bool = True) -> str:
        """从存储下载文件到本地路径。

        :param path: 带 scheme 前缀的存储路径
        :param local_path: 本地目标路径，None 则用临时文件
        :param allow_fallback: False 时 local:// 路径与 OSS 读取失败都抛
            StorageUnavailableError，不从本地降级副本取（INT-1805）
        :return: 本地文件路径
        """
        scheme, category, key = self._parse_path(path)
        if not local_path:
            suffix = os.path.splitext(key)[-1] or '.tmp'
            local_path = tempfile.mktemp(suffix=suffix)

        if scheme == 'local':
            if not allow_fallback and not self._local_backend():
                raise StorageUnavailableError(
                    f'禁止从本地降级副本读取（allow_fallback=False）: {path}')
            src = self._local_path(category, key)
            if not os.path.isfile(src):
                cold = self._cold_path(category, key)
                if os.path.isfile(cold):
                    src = cold
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                shutil.copy2(src, local_path)
                return local_path
            data = self._read_cold_bytes(category, key)
            if data is None:
                raise FileNotFoundError(f'文件不存在（本地与冷存均无）: {path}')
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            with open(local_path, 'wb') as f:
                f.write(data)
            return local_path

        # scheme == 'oss' 或无前缀（默认 OSS）
        if self._local_cache_enabled():
            cache = self._cache_path(category, key)
            if os.path.isfile(cache):
                target = local_path
                if os.path.abspath(target) == os.path.abspath(cache):
                    target = tempfile.mktemp(
                        suffix=os.path.splitext(key)[-1] or '.tmp')
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(cache, target)
                return target
        if self._server_fetch_base():
            try:
                data = self._fetch_bytes_via_server(category, key)
                if data is not None:
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    with open(local_path, 'wb') as f:
                        f.write(data)
                    self._write_local_cache(category, key, data)
                    return local_path
            except Exception as e:
                _warn_oss_throttled(
                    f'load_file server proxy failed, try OSS: {e}',
                    category=category)
        if self._local_backend():
            for src in (self._cache_path(category, key),
                        self._local_path(category, key)):
                if os.path.exists(src):
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    shutil.copy2(src, local_path)
                    return local_path
            raise FileNotFoundError(f'文件不存在（本地存储根）: {path}')
        if _oss_fallback_forbidden():
            # 执行机 audio_agent 不持有 COS 凭据：只允许经服务器网关取流
            raise StorageUnavailableError(
                f'执行机禁止直连 OSS 回落（须配置 STORAGE_SERVER_FETCH_URL 经服务器取流）: {path}')
        try:
            return self._oss.download_file(category, key, local_path)
        except Exception as e:
            _warn_oss_throttled(
                f'load_file OSS failed, try local: {e}',
                category=category)
            if not allow_fallback:
                raise StorageUnavailableError(
                    f'OSS 读取失败，且调用方禁止本地降级: {path}: {e}') from e
            # 尝试从本地持久缓存/本地降级副本读取
            for src in (self._cache_path(category, key),
                        self._local_path(category, key)):
                if os.path.exists(src):
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    shutil.copy2(src, local_path)
                    return local_path
            # 执行产物：本地冷存副本 / 执行器冷读接口
            cold_data = self._read_cold_bytes(category, key)
            if cold_data is not None:
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                with open(local_path, 'wb') as f:
                    f.write(cold_data)
                return local_path
            raise FileNotFoundError(f'文件不存在（OSS 和本地均无）: {path}')

    def load_bytes(self, path: str, allow_fallback: bool = True) -> bytes:
        """从存储读取文件为字节数据。

        allow_fallback=False → path 为 local:// 或 OSS 读取失败都抛
        StorageUnavailableError，不从本地降级副本读（INT-1805）
        """
        scheme, category, key = self._parse_path(path)

        if scheme == 'local':
            if not allow_fallback and not self._local_backend():
                raise StorageUnavailableError(
                    f'禁止从本地降级副本读取（allow_fallback=False）: {path}')
            src = self._local_path(category, key)
            if not os.path.isfile(src):
                cold = self._cold_path(category, key)
                if os.path.isfile(cold):
                    src = cold
            if os.path.isfile(src):
                with open(src, 'rb') as f:
                    return f.read()
            cold_data = self._read_cold_bytes(category, key)
            if cold_data is not None:
                return cold_data
            raise FileNotFoundError(f'文件不存在（本地与冷存均无）: {path}')

        # scheme == 'oss' 或无前缀
        if self._local_cache_enabled():
            cache = self._cache_path(category, key)
            if os.path.isfile(cache):
                with open(cache, 'rb') as f:
                    return f.read()
        if self._server_fetch_base():
            try:
                data = self._fetch_bytes_via_server(category, key)
                if data is not None:
                    self._write_local_cache(category, key, data)
                    return data
            except Exception as e:
                _warn_oss_throttled(
                    f'load_bytes server proxy failed, try OSS: {e}',
                    category=category)
        if self._local_backend():
            for src in (self._cache_path(category, key),
                        self._local_path(category, key)):
                if os.path.exists(src):
                    with open(src, 'rb') as f:
                        return f.read()
            raise FileNotFoundError(f'文件不存在（本地存储根）: {path}')
        if _oss_fallback_forbidden():
            raise StorageUnavailableError(
                f'执行机禁止直连 OSS 回落（须配置 STORAGE_SERVER_FETCH_URL 经服务器取流）: {path}')
        try:
            data = self._oss.download_bytes(category, key)
            # 读时回填本地持久缓存（STORAGE_LOCAL_CACHE_WRITE 关闭时为空操作）：
            # 历史对象（如 30 天热存期内的原始报文）首次读取后即留本地副本
            self._write_local_cache(category, key, data)
            return data
        except Exception as e:
            _warn_oss_throttled(
                f'load_bytes OSS failed, try local: {e}',
                category=category)
            if not allow_fallback:
                raise StorageUnavailableError(
                    f'OSS 读取失败，且调用方禁止本地降级: {path}: {e}') from e
            for src in (self._cache_path(category, key),
                        self._local_path(category, key)):
                if os.path.exists(src):
                    with open(src, 'rb') as f:
                        return f.read()
            # 执行产物：本地冷存副本 / 执行器冷读接口
            cold_data = self._read_cold_bytes(category, key)
            if cold_data is not None:
                return cold_data
            raise FileNotFoundError(f'文件不存在（OSS 和本地均无）: {path}')

    def load_stream(self, path: str) -> BinaryIO:
        """从存储读取文件流。

        注意：本地降级模式下返回文件句柄，调用方负责关闭。
        """
        scheme, category, key = self._parse_path(path)

        if scheme == 'local':
            src = self._local_path(category, key)
            return open(src, 'rb')

        if self._local_cache_enabled():
            cache = self._cache_path(category, key)
            if os.path.isfile(cache):
                return open(cache, 'rb')
            # 未命中且允许写缓存：回源一次并永久落盘（先写临时文件再原子替换，
            # 避免并发读看到半截文件），后续请求直接命中本地。
            if self._local_cache_write_enabled():
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                tmp = f'{cache}.tmp-{os.getpid()}-{threading.get_ident()}'
                try:
                    self._oss.download_file(category, key, tmp)
                    os.replace(tmp, cache)
                    return open(cache, 'rb')
                except Exception as e:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    _warn_oss_throttled(
                        f'load_stream 回源落缓存失败，改为直读流: {e}',
                        category=category)

        if self._local_backend():
            for src in (self._cache_path(category, key),
                        self._local_path(category, key)):
                if os.path.isfile(src):
                    return open(src, 'rb')
            raise FileNotFoundError(f'文件不存在（本地存储根）: {path}')

        return self._oss.download_stream(category, key)

    # ---- 公开 API：管理 ----

    def exists(self, path: str) -> bool:
        """检查文件是否存在。"""
        scheme, category, key = self._parse_path(path)

        if scheme == 'local':
            return (os.path.exists(self._local_path(category, key))
                    or os.path.exists(self._cold_path(category, key))
                    or self._stat_cold(category, key) is not None)

        if self._local_cache_enabled() and os.path.isfile(
                self._cache_path(category, key)):
            return True

        if self._local_backend():
            return (os.path.isfile(self._cache_path(category, key))
                    or os.path.isfile(self._local_path(category, key))
                    or os.path.isfile(self._cold_path(category, key)))

        # OSS
        try:
            if self._oss.exists(category, key):
                return True
        except Exception as e:
            log_not_emit('DEBUG', _MODULE_NAME,
                         f'exists OSS check failed: {e}', category=category)
        # 也检查本地持久缓存/本地降级副本
        if (os.path.exists(self._cache_path(category, key))
                or os.path.exists(self._local_path(category, key))
                or os.path.exists(self._cold_path(category, key))):
            return True
        # 执行产物：执行器本地冷存
        return self._stat_cold(category, key) is not None

    def get_size(self, path: str) -> int | None:
        """查询对象字节大小；不存在/异常返回 None（供流式响应回填 Content-Length）。"""
        scheme, category, key = self._parse_path(path)
        if scheme == 'local':
            for src in (self._local_path(category, key),
                        self._cold_path(category, key)):
                try:
                    return os.path.getsize(src)
                except OSError:
                    continue
            cold = self._stat_cold(category, key)
            return int(cold['sizeBytes']) if cold else None
        cache = self._cache_path(category, key)
        if self._local_cache_enabled() and os.path.isfile(cache):
            try:
                return os.path.getsize(cache)
            except OSError:
                return None
        if self._local_backend():
            for src in (self._cache_path(category, key),
                        self._local_path(category, key),
                        self._cold_path(category, key)):
                try:
                    return os.path.getsize(src)
                except OSError:
                    continue
            return None
        if self._server_fetch_base():
            # 服务器代理回源没有本地 size；尝试直接 HEAD OSS
            pass
        try:
            size = self._oss.get_size(category, key)
            if size is not None:
                return size
        except Exception:
            pass
        cold = self._stat_cold(category, key)
        return int(cold['sizeBytes']) if cold else None

    def delete(self, path: str) -> None:
        """删除文件（OSS 和本地降级副本都会清理）。"""
        scheme, category, key = self._parse_path(path)

        # 先删 OSS（local 后端没有对象存储）
        if scheme != 'local' and not self._local_backend():
            try:
                self._oss.delete_object(category, key)
            except Exception as e:
                log_not_emit('DEBUG', _MODULE_NAME,
                             f'delete OSS object failed (may not exist): {e}',
                             category=category)
        # 再删本地降级副本
        for local in (self._local_path(category, key),
                      self._cold_path(category, key)):
            if os.path.exists(local):
                try:
                    os.remove(local)
                except Exception as e:
                    log_not_emit('DEBUG', _MODULE_NAME,
                                 f'delete local copy failed: {e}', category=category)

    def _list_local_tree(self, base_dir: str, category: str,
                         prefix: str = '') -> list:
        """列举本地目录树下的条目（key 相对 category 根）。"""
        local_base = os.path.join(base_dir, category)
        local_root = os.path.join(local_base, prefix) if prefix else local_base
        results = []
        if not os.path.isdir(local_root):
            return results
        for root, _dirs, files in os.walk(local_root):
            for fname in files:
                full = os.path.join(root, fname)
                rel = os.path.relpath(full, local_base).replace(os.sep, '/')
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                results.append({
                    'key': rel,
                    'sizeBytes': st.st_size,
                    'lastModified': datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                })
        return results

    def list_objects(self, category: str, prefix: str = '') -> list:
        """列出指定类别+前缀下的对象 key 列表。

        :param category: 存储类别（如 'case_result', 'archives'）
        :param prefix: key 前缀
        :return: 逻辑 key 列表（不含 category/ 前缀）
        """
        if self._is_dual_write(category):
            return [it['key'] for it in self.list_objects_with_meta(category, prefix)]
        if not self._local_backend():
            try:
                return self._oss.list_objects(category, prefix)
            except Exception as e:
                _warn_oss_throttled(
                    f'list_objects OSS failed: {e}',
                    category=category)
        # 回退：列举本地降级副本（local 后端只走这里）
        return [it['key'] for it in self._list_local_tree(
            BaseConfig.STORAGE_LOCAL_ROOT, category, prefix)]

    def list_objects_with_meta(self, category: str, prefix: str = '') -> list:
        """列出指定类别+前缀下的对象 key 及元数据（sizeBytes/lastModified）。

        INT-786：归档全局文件清单需要对象元数据（S3 Size/LastModified，本地降级
        对应取 st_size / st_mtime）。archivedAt 口径以对象 LastModified 为准。
        执行产物 category：对象存储（热）+ 本地冷存 + 执行器冷存合并去重。
        :param category: 存储类别（如 'archives'）
        :param prefix: key 前缀
        :return: [{key, sizeBytes, lastModified}]（key 为逻辑 key，不含 category/ 前缀）
        """
        if not self._is_dual_write(category):
            if not self._local_backend():
                try:
                    return self._oss.list_objects_with_meta(category, prefix)
                except Exception as e:
                    _warn_oss_throttled(
                        f'list_objects_with_meta OSS failed: {e}',
                        category=category)
            return self._list_local_tree(
                BaseConfig.STORAGE_LOCAL_ROOT, category, prefix)

        merged = {}

        def _merge(items):
            for item in items or []:
                key = item.get('key')
                if key:
                    merged.setdefault(key, item)

        if not self._local_backend():
            try:
                _merge(self._oss.list_objects_with_meta(category, prefix))
            except Exception as e:
                _warn_oss_throttled(
                    f'list_objects_with_meta OSS failed: {e}',
                    category=category)
        _merge(self._list_local_tree(
            BaseConfig.STORAGE_LOCAL_ROOT, category, prefix))
        _merge(self._list_local_tree(self._cold_root(), category, prefix))
        if getattr(BaseConfig, 'ARTIFACT_COLD_READ_ENABLED', False):
            try:
                from shared.clients.artifact_client import list_artifacts
                _merge(list_artifacts(category, prefix))
            except Exception as e:
                log_not_emit('DEBUG', _MODULE_NAME,
                             f'cold list via artifact service failed: {e}',
                             category=category)
        return sorted(merged.values(), key=lambda item: item['key'])

    def get_url(self, path: str, expires: int = 3600) -> Optional[str]:
        """获取文件访问 URL。

        OSS 模式：返回预签名 URL
        本地降级模式：返回 None（调用方应改用 load_file/load_bytes）
        """
        scheme, category, key = self._parse_path(path)

        if scheme == 'local' or self._local_backend():
            return None

        if self._is_dual_write(category):
            # 热存对象已被 30 天清扫：不能返回指向不存在对象的预签名 URL，
            # 交由调用方走网关/load_bytes（可回源执行器本地冷存）
            try:
                if not self._oss.exists(category, key):
                    return None
            except Exception as e:
                _warn_oss_throttled(
                    f'get_url OSS exists check failed: {e}', category=category)
                return None

        try:
            return self._oss.get_presigned_url(category, key, expires=expires)
        except Exception as e:
            _warn_oss_throttled(
                f'get_url OSS failed: {e}', category=category)
            return None

    # ---- 便捷方法 ----

    def build_path(self, category: str, key: str, prefer_oss: bool = True) -> str:
        """构建带 scheme 前缀的存储路径。

        :param prefer_oss: True 返回 oss:// 前缀（默认）；
                            False 返回 local:// 前缀
        """
        scheme = _SCHEME_OSS if prefer_oss else _SCHEME_LOCAL
        return f'{scheme}{category}/{key}'

    @staticmethod
    def build_download_url(file_path: str) -> str:
        """网关音频字节流地址（AUDIO_STREAM_VIA_GATEWAY 开启时的播放 URL）。

        相对地址：内嵌短效签名 token（`<audio>` 无法带 Authorization 头），
        浏览器直接挂到 `<audio src>` 原生流式播放（边下边播，不整包取 blob）；
        音频由服务器从桶内网读取后转发，计服务器出流量、不计桶公网下行。
        """
        from shared.infrastructure.media_token import sign_media_token
        from shared.utils.base_path import with_base_path

        return with_base_path('/api/v1/audios/download?' + urllib.parse.urlencode({
            'path': file_path,
            'token': sign_media_token(file_path),
        }))

    @staticmethod
    def build_key(task_id, case_id, device_sn, filename) -> str:
        """构建标准存储 key：{task_id}/{case_id}/{device_sn}/{filename}"""
        return f"{task_id}/{case_id}/{device_sn}/{filename}"


# 模块级单例
storage = Storage()


# ==================== 模块级便捷函数 ====================
# 供各服务调用，提供 OSS 存储读写能力。

def storage_save_bytes(data: bytes, bucket: str, key: str,
                      content_type: str = 'application/octet-stream') -> str:
    """保存字节数据到存储，返回带 scheme 前缀的 path"""
    return storage.save_bytes(data, bucket, key, content_type=content_type)


def storage_load_bytes(path: str) -> bytes:
    """从存储加载字节数据"""
    return storage.load_bytes(path)


def storage_exists(path: str) -> bool:
    """检查存储对象是否存在"""
    return storage.exists(path)
