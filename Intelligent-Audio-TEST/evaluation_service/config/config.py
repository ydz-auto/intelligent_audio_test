"""Evaluation Service 领域配置"""
import os
from shared.infrastructure.config import BaseConfig, _get_bool


class Config(BaseConfig):
    PORT = int(os.environ.get('PORT', 5004))
    GRPC_PORT = int(os.environ.get('GRPC_PORT', 51091))
    SERVICE_NAME = 'evaluation_service'
    # 音频 oss:// 引用是否直连对象存储（由 eval_server 解析）。
    # 生产默认 True（避免大音频经隧道 multipart）；本地栈 / eval_server 无法访问
    # 同一对象存储时置 False：平台侧下载（支持本地静态副本兜底）后 multipart 上传。
    EVAL_AUDIO_OSS_PASSTHROUGH = _get_bool('EVAL_AUDIO_OSS_PASSTHROUGH', True)
