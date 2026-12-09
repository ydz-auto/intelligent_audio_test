"""
OSS 客户端封装 - S3 兼容对象存储（腾讯 COS / 自建 RustFS / MinIO / AWS S3）

通过 STORAGE_BACKEND 切换后端（见 shared/infrastructure/config.py）：
  cos    —— 腾讯云 COS，OSS_ENDPOINT=https://cos.<region>.myqcloud.com，virtual 寻址
  rustfs —— 自建 RustFS，OSS_ENDPOINT=http://<host>:9000，path 寻址
  local  —— 不使用本客户端（Storage 直接落本地磁盘），工厂方法不会被调用
  auto   —— 兼容旧部署，沿用以上 endpoint 的既有行为

预签名 URL 的签名 endpoint 取 OSS_PUBLIC_ENDPOINT（INT-1719，空串回落
OSS_ENDPOINT）：它是对浏览器/第三方暴露的地址，容器部署下与内部读写地址不同。

所有服务通过此客户端上传/下载文件，不直接操作本地磁盘路径。
"""
import os
import io
import logging
import threading
from typing import Optional, BinaryIO
from urllib.parse import urlsplit, urlunsplit

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from shared.infrastructure.config import BaseConfig

logger = logging.getLogger(__name__)


def _prepare_backend() -> str:
    """按 STORAGE_BACKEND 推导 S3 兼容细节，返回寻址风格（path/virtual/空）。

    COS 的 S3 接口只接受 virtual-hosted style，且不支持新版 boto3 默认的
    CRC64NVME 校验和（会 400/NotImplemented）。两个开关通过 AWS_* 环境变量
    关闭，老版本 botocore 会忽略，不影响 RustFS/MinIO。
    """
    backend = getattr(BaseConfig, 'STORAGE_BACKEND', 'auto')
    if backend == 'cos':
        os.environ.setdefault('AWS_REQUEST_CHECKSUM_CALCULATION', 'when_required')
        os.environ.setdefault('AWS_RESPONSE_CHECKSUM_VALIDATION', 'when_required')
    style = (getattr(BaseConfig, 'OSS_ADDRESSING_STYLE', '') or '').strip().lower()
    return style if style in ('path', 'virtual') else ''


def _build_config(style: str, **overrides) -> BotoConfig:
    """构造 botocore Config，按后端附加 s3 寻址风格（空则沿用 boto 默认）。"""
    kwargs = dict(overrides)
    if style:
        kwargs['s3'] = {'addressing_style': style}
    return BotoConfig(**kwargs)


def _normalize_endpoint(endpoint: str) -> str:
    """统一 OSS endpoint 宿主地址（INT-1348）。

    localhost 常同时解析到 ::1 与 127.0.0.1；OSS（RustFS）只绑 IPv4 时，
    boto3 走 ::1 的 SYN 悬挂到超时（delete_object 60s 阻塞的根因之一）。
    统一改写为 127.0.0.1 消除解析歧义；非 localhost 端点原样返回。
    """
    if not endpoint:
        return endpoint
    parts = urlsplit(endpoint)
    if parts.hostname != 'localhost':
        return endpoint
    host = '127.0.0.1'
    netloc = f'{host}:{parts.port}' if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class OSSClient:
    """
    S3 兼容对象存储客户端（单例）

    Bucket 命名约定：
      audios/        - 音频文件（原始上传、重采样后）
      case-result/  - E2E 测试设备采集结果
      ref-params/    - 参考参数文件
      reports/      - 生成的报告文件
      archives/     - 归档文件
      temp/          - 临时文件（重采样中间文件等，带 TTL）
    """
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def _ensure_init(self):
        """延迟初始化（双重检查锁），首次使用时才连接 OSS。"""
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self._init()
            self._initialized = True

    def is_available(self) -> bool:
        """探测 OSS 是否可用（head_bucket 探活，走管理类短超时快速失败）。"""
        try:
            self._ensure_init()
            self._admin_client.head_bucket(Bucket=self._bucket('audios'))
            return True
        except Exception:
            return False

    def check_connectivity(self):
        """连通性自检（INT-84）：head_bucket 探活，返回 (是否可用, 失败原因)。

        与 is_available 的差异：携带失败原因，供启动自检一次性输出诊断信息
        （凭据/endpoint 配置错误时指向问题，而非静默 False）。走管理类短超时。
        """
        try:
            self._ensure_init()
            self._admin_client.head_bucket(Bucket=self._bucket('audios'))
            return True, ''
        except Exception as e:
            return False, str(e)

    def _init(self):
        # 后端差异（COS virtual-hosted / RustFS path-style）统一在客户端配置里落地，
        # 调用方无需感知 STORAGE_BACKEND。
        style = _prepare_backend()
        # INT-1348：localhost 统一改写 127.0.0.1，避免 ::1/IPv4 解析歧义悬挂
        endpoint = _normalize_endpoint(BaseConfig.OSS_ENDPOINT)
        access_key = BaseConfig.OSS_ACCESS_KEY
        secret_key = BaseConfig.OSS_SECRET_KEY
        if not access_key or not secret_key:
            raise RuntimeError('未配置 OSS_ACCESS_KEY 或 OSS_SECRET_KEY 环境变量')

        self._client = boto3.client(
            's3',
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=_build_config(
                style,
                retries={'max_attempts': 3, 'mode': 'standard'},
                connect_timeout=5,
                read_timeout=60,
            ),
            region_name=BaseConfig.OSS_REGION,
        )

        # 预签名客户端（INT-1719）：签名用 endpoint 取「对浏览器/第三方暴露」的公共
        # 地址（OSS_PUBLIC_ENDPOINT），与内部读写 endpoint 解耦。容器里 OSS_ENDPOINT
        # 是服务名（rustfs:9000），签进 URL 交给宿主浏览器会 ERR_NAME_NOT_RESOLVED。
        # 按公共 endpoint 独立客户端直接签名，而不是生成后改 URL 前缀：SigV4 下 Host
        # 参与签名，前缀替换会变成 SignatureDoesNotMatch 403。
        # 公共值未配置（空串）或归一后与内部一致时直接复用主客户端——宿主/单机部署
        # 零行为变化，也不多建一条连接池。一致性用去尾斜杠比较，避免仅写法差异重复建。
        public_endpoint = _normalize_endpoint(BaseConfig.OSS_PUBLIC_ENDPOINT or '')
        if public_endpoint and public_endpoint.rstrip('/') != endpoint.rstrip('/'):
            logger.info('OSS 预签名 endpoint=%s（内部读写 endpoint=%s，'
                        'OSS_PUBLIC_ENDPOINT）', public_endpoint, endpoint)
            # 参数（key/secret/region/重试超时）与主客户端一致；签名是纯本地计算，
            # 不访问 OSS，因此**不**对公共客户端重复 _ensure_buckets_exist（公共地址
            # 未必从本进程可达，如宿主端口）。
            self._presign_client = boto3.client(
                's3',
                endpoint_url=public_endpoint,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                config=_build_config(
                    style,
                    retries={'max_attempts': 3, 'mode': 'standard'},
                    connect_timeout=5,
                    read_timeout=60,
                ),
                region_name=BaseConfig.OSS_REGION,
            )
        else:
            self._presign_client = self._client

        # 管理类短超时客户端（INT-1348）：delete_object/exists/delete_prefix 等
        # 管理操作对超时不敏感，复用长 read_timeout（60s）× 3 次重试会在 OSS
        # 不可达/响应慢时把调用悬挂到网关 gRPC 60s 截止之后（DEADLINE_EXCEEDED
        # 400，DB 记录已删但响应超时）。独立短超时客户端快速失败，由上层
        # try/except 兜底保证业务操作照常进行。
        # retries 用 total_max_attempts（总尝试次数，含首次）：OSS_ADMIN_MAX_ATTEMPTS
        # 即总尝试次数，默认 2 = 首次 + 1 次重试。不用 max_attempts（botocore 语义为
        # 重试次数，总尝试 = max_attempts + 1，易误解，INT-1348 验收打回收口）。
        self._admin_client = boto3.client(
            's3',
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=_build_config(
                style,
                retries={'total_max_attempts': BaseConfig.OSS_ADMIN_MAX_ATTEMPTS,
                         'mode': 'standard'},
                connect_timeout=BaseConfig.OSS_ADMIN_CONNECT_TIMEOUT_SECONDS,
                read_timeout=BaseConfig.OSS_ADMIN_READ_TIMEOUT_SECONDS,
            ),
            region_name=BaseConfig.OSS_REGION,
        )

        # 下载代理客户端（仅「本机主栈 + 云端薄壳」形态）：COS 下载经云端 CONNECT
        # 代理（ssh 隧道 → 云端内网）拉取，计服务器内网流量而非桶公网下行。
        # 只作用于下载（get_object / download_file），上传与管理操作仍直连。
        # 未配置时复用主客户端（方案甲/生产零行为变化）。
        proxy_url = (getattr(BaseConfig, 'OSS_DOWNLOAD_PROXY_URL', '') or '').strip()
        if proxy_url:
            logger.info('OSS 下载经代理 %s（上传/HEAD 仍直连）', proxy_url)
            self._download_client = boto3.client(
                's3',
                endpoint_url=endpoint,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                config=_build_config(
                    style,
                    retries={'total_max_attempts': BaseConfig.OSS_DOWNLOAD_MAX_ATTEMPTS,
                             'mode': 'standard'},
                    connect_timeout=5,
                    read_timeout=BaseConfig.OSS_DOWNLOAD_READ_TIMEOUT_SECONDS,
                    proxies={'http': proxy_url, 'https': proxy_url},
                ),
                region_name=BaseConfig.OSS_REGION,
            )
        else:
            self._download_client = self._client

        # 单桶模式：OSS_BUCKET_NAME 非空时，所有 category 共用此桶，
        # key 统一拼成 {OSS_KEY_PREFIX}/{category}/{key}。
        # 不配置则回退到多桶模式（向后兼容）。
        self._single_bucket = BaseConfig.OSS_BUCKET_NAME or ''
        self._key_prefix = BaseConfig.OSS_KEY_PREFIX.strip('/')

        # 多桶模式 bucket 名称
        self._buckets = {
            'audios': BaseConfig.OSS_BUCKET_AUDIOS,
            'case_result': BaseConfig.OSS_BUCKET_CASE_RESULT,
            'ref_params': BaseConfig.OSS_BUCKET_REF_PARAMS,
            'reports': BaseConfig.OSS_BUCKET_REPORTS,
            'archives': BaseConfig.OSS_BUCKET_ARCHIVES,
            'temp': BaseConfig.OSS_BUCKET_TEMP,
            'raw_chunks': BaseConfig.OSS_BUCKET_RAW_CHUNKS,
        }

        # 首次连接时自动创建所需 bucket（若不存在）
        self._ensure_buckets_exist()

    def _bucket(self, category: str) -> str:
        """返回 category 对应的 bucket 名（单桶模式返回统一桶名）"""
        if self._single_bucket:
            return self._single_bucket
        bucket = self._buckets.get(category)
        if not bucket:
            raise ValueError(f"Unknown OSS category: {category}")
        return bucket

    def _ensure_buckets_exist(self):
        """首次连接时自动创建所需 bucket（若不存在）。

        单桶模式：检查/创建统一桶名；
        多桶模式：遍历所有已配置的 bucket 名称。
        """
        if self._single_bucket:
            bucket_names = [self._single_bucket]
        else:
            bucket_names = [b for b in self._buckets.values() if b]
        for name in bucket_names:
            if not name:
                continue
            try:
                self._client.head_bucket(Bucket=name)
            except ClientError as e:
                err_code = e.response.get('Error', {}).get('Code', '')
                if err_code in ('404', 'NoSuchBucket'):
                    try:
                        self._client.create_bucket(Bucket=name)
                        logger.info(f"OSS bucket 已自动创建: {name}")
                    except ClientError as ce:
                        logger.warning(f"创建 OSS bucket 失败: {name} - {ce}")
                else:
                    logger.warning(f"检查 OSS bucket 存在性失败: {name} (code={err_code})")
            except Exception as e:
                logger.warning(f"检查 OSS bucket 存在性失败: {name} - {e}")

    def _full_key(self, category: str, key: str) -> str:
        """生成实际存储的 OSS key。

        单桶模式：{OSS_KEY_PREFIX}/{category}/{key}
        多桶模式：{key}（原样返回）
        """
        if not self._single_bucket:
            return key
        parts = []
        if self._key_prefix:
            parts.append(self._key_prefix)
        parts.append(category)
        parts.append(key.lstrip('/'))
        return '/'.join(parts)

    def _strip_key(self, category: str, full_key: str) -> str:
        """从实际存储的 OSS key 还原出逻辑 key（去掉前缀）。

        单桶模式：{OSS_KEY_PREFIX}/{category}/{key} → {key}
        多桶模式：原样返回
        """
        if not self._single_bucket:
            return full_key
        # 构造期望的前缀
        prefix_parts = []
        if self._key_prefix:
            prefix_parts.append(self._key_prefix)
        prefix_parts.append(category)
        prefix = '/'.join(prefix_parts) + '/'
        if full_key.startswith(prefix):
            return full_key[len(prefix):]
        return full_key

    # ---- 上传 ----

    def upload_file(self, local_path: str, category: str, key: str) -> str:
        """
        上传本地文件到 OSS

        :param local_path: 本地文件路径
        :param category: 存储类别（audios/case_result/ref_params/reports/archives/temp）
        :param key: 逻辑 key（如 task_123/case_456/device_sn/audio.wav）
        :return: 逻辑 key（单桶模式下实际存储 key 带前缀，返回值与输入一致）
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        self._client.upload_file(local_path, bucket, full_key)
        return key

    def upload_bytes(self, data: bytes, category: str, key: str, content_type: Optional[str] = None) -> str:
        """上传字节数据到 OSS"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        extra_args = {'ContentType': content_type} if content_type else {}
        self._client.upload_fileobj(io.BytesIO(data), bucket, full_key, ExtraArgs=extra_args)
        return key

    def upload_stream(self, stream: BinaryIO, category: str, key: str, content_type: Optional[str] = None) -> str:
        """上传文件流到 OSS"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        extra_args = {'ContentType': content_type} if content_type else {}
        self._client.upload_fileobj(stream, bucket, full_key, ExtraArgs=extra_args)
        return key

    # ---- 下载 ----

    def download_file(self, category: str, key: str, local_path: str) -> str:
        """
        从 OSS 下载文件到本地

        :param category: 存储类别
        :param key: 逻辑 key
        :param local_path: 本地目标路径
        :return: 本地文件路径
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        self._download_client.download_file(bucket, full_key, local_path)
        return local_path

    def download_bytes(self, category: str, key: str) -> bytes:
        """从 OSS 下载文件为字节"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        obj = self._download_client.get_object(Bucket=bucket, Key=full_key)
        return obj['Body'].read()

    def download_stream(self, category: str, key: str) -> BinaryIO:
        """从 OSS 下载文件流（不读入内存）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        obj = self._download_client.get_object(Bucket=bucket, Key=full_key)
        return obj['Body']

    def get_size(self, category: str, key: str) -> int | None:
        """查询对象字节大小（head_object；不存在/异常返回 None）。"""
        try:
            self._ensure_init()
            bucket = self._bucket(category)
            full_key = self._full_key(category, key)
            head = self._client.head_object(Bucket=bucket, Key=full_key)
            return int(head.get('ContentLength') or 0) or None
        except Exception:
            return None

    # ---- 临时文件（下载→处理→上传）----

    def download_to_temp(self, category: str, key: str, suffix: str = '.tmp') -> str:
        """
        从 OSS 下载文件到本地临时路径，处理后上传回 OSS

        典型用法（音频重采样）：
            tmp = oss.download_to_temp('audios', key, '.wav')
            # ffmpeg 重采样 tmp -> resampled.wav
            oss.upload_file(resampled_path, 'audios', new_key)
            os.remove(tmp); os.remove(resampled_path)
        """
        self._ensure_init()
        import tempfile
        local_path = tempfile.mktemp(suffix=suffix)
        return self.download_file(category, key, local_path)

    # ---- 管理 ----

    def exists(self, category: str, key: str) -> bool:
        """检查对象是否存在（走管理类短超时快速失败）。"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        try:
            self._admin_client.head_object(Bucket=bucket, Key=full_key)
            return True
        except ClientError:
            return False

    def delete(self, category: str, key: str):
        """删除对象（走管理类短超时快速失败，INT-1348）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        self._admin_client.delete_object(Bucket=bucket, Key=full_key)

    def list_objects(self, category: str, prefix: str = '') -> list:
        """列出对象 key 列表（返回逻辑 key，已去掉前缀）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_prefix = self._full_key(category, prefix)
        resp = self._client.list_objects_v2(Bucket=bucket, Prefix=full_prefix)
        return [self._strip_key(category, obj['Key']) for obj in resp.get('Contents', [])]

    def list_objects_with_meta(self, category: str, prefix: str = '') -> list:
        """列出对象 key 及元数据（Size/LastModified）。

        INT-786：归档全局文件清单需要文件名/大小/归档时间（LastModified）。
        分页拉取全部对象（list_objects_v2 单次最多 1000 条）。
        :return: [{key, sizeBytes, lastModified}]（key 为逻辑 key，已去掉前缀）
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_prefix = self._full_key(category, prefix)
        result = []
        paginator = self._client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=full_prefix):
            for obj in page.get('Contents', []):
                result.append({
                    'key': self._strip_key(category, obj['Key']),
                    'sizeBytes': obj.get('Size', 0),
                    'lastModified': obj.get('LastModified'),
                })
        return result

    def get_presigned_url(self, category: str, key: str, expires: int = 3600) -> str:
        """
        生成预签名 URL（前端直传/直下）

        签名 endpoint 走 OSS_PUBLIC_ENDPOINT（未配置则回落 OSS_ENDPOINT），
        保证返回给浏览器/第三方的 URL 可从容器外解析（INT-1719）。

        :param expires: 过期秒数（默认 1 小时）
        :return: 预签名 URL
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        return self._presign_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket, 'Key': full_key},
            ExpiresIn=expires,
        )

    def get_upload_presigned_url(self, category: str, key: str, expires: int = 3600) -> str:
        """生成上传预签名 URL（前端直传，INT-1719 起走公共 endpoint 签名）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        return self._presign_client.generate_presigned_url(
            'put_object',
            Params={'Bucket': bucket, 'Key': full_key},
            ExpiresIn=expires,
        )

    # ---- S3 Multipart Upload（前端分片直传 OSS）----

    def create_multipart_upload(self, category: str, key: str) -> str:
        """初始化分片上传，返回 Upload ID"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        resp = self._client.create_multipart_upload(Bucket=bucket, Key=full_key)
        return resp['UploadId']

    def get_part_upload_presigned_url(self, category: str, key: str, upload_id: str,
                                       part_number: int, expires: int = 3600) -> str:
        """生成单个分片上传的预签名 URL（前端直传分片到 OSS，INT-1719 起走公共 endpoint 签名）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        return self._presign_client.generate_presigned_url(
            'upload_part',
            Params={
                'Bucket': bucket,
                'Key': full_key,
                'UploadId': upload_id,
                'PartNumber': part_number,
            },
            ExpiresIn=expires,
        )

    def complete_multipart_upload(self, category: str, key: str, upload_id: str,
                                   parts: list) -> dict:
        """完成分片上传，合并 OSS 端的分片

        :param parts: [{'PartNumber': 1, 'ETag': '"xxx"'}, ...]
        :return: CompleteMultipartUpload 响应
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        resp = self._client.complete_multipart_upload(
            Bucket=bucket,
            Key=full_key,
            UploadId=upload_id,
            MultipartUpload={'Parts': parts},
        )
        return resp

    def abort_multipart_upload(self, category: str, key: str, upload_id: str):
        """取消分片上传，清理已上传的分片"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        self._client.abort_multipart_upload(
            Bucket=bucket,
            Key=full_key,
            UploadId=upload_id,
        )

    def list_multipart_parts(self, category: str, key: str, upload_id: str) -> list:
        """列出已上传的分片（用于断点续传）"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        resp = self._client.list_parts(
            Bucket=bucket,
            Key=full_key,
            UploadId=upload_id,
        )
        return resp.get('Parts', [])

    def delete_object(self, category: str, key: str):
        """删除单个对象。

        INT-1348：走管理类短超时客户端——OSS 不可达/响应慢时数秒内快速失败
        （主客户端 read_timeout=60×3 次重试会把调用悬挂到网关 gRPC 截止之后）。
        删除是尽力而为，由上层 try/except 兜底保证业务记录删除照常进行。
        """
        self._ensure_init()
        bucket = self._bucket(category)
        full_key = self._full_key(category, key)
        self._admin_client.delete_object(Bucket=bucket, Key=full_key)

    def delete_prefix(self, category: str, prefix: str):
        """批量删除指定前缀下的所有对象（走管理类短超时快速失败）。"""
        self._ensure_init()
        bucket = self._bucket(category)
        full_prefix = self._full_key(category, prefix)
        resp = self._admin_client.list_objects_v2(Bucket=bucket, Prefix=full_prefix)
        objects = [{'Key': obj['Key']} for obj in resp.get('Contents', [])]
        if objects:
            self._admin_client.delete_objects(Bucket=bucket, Delete={'Objects': objects})

    # ---- 便捷方法 ----

    def build_key(self, task_id, case_id, device_sn, filename) -> str:
        """构建标准 OSS key：{task_id}/{case_id}/{device_sn}/{filename}"""
        return f"{task_id}/{case_id}/{device_sn}/{filename}"


# 模块级单例
oss = OSSClient()
