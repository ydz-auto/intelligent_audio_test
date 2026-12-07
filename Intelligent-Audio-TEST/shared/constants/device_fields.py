"""设备/API 原始结果字段映射"""

# 结果音频标准键名（API/实时识别结果输出约定，禁止各处硬编码字面量）
# - 归档键：AI 回传音频的内部归档引用（algorithm_result.ai_wav）
# - 输出键：详情页可播放音频的标准输出字段（response_audio）
RESULT_AUDIO_ARCHIVE_KEY = 'ai_wav'
RESULT_AUDIO_RESPONSE_KEY = 'response_audio'

# 设备原始结果字段 → 字段类型
DEVICE_FIELDS = {
    'start_ms': 'timestamp',
    'end_ms': 'timestamp',
    'first_frame_ms': 'timestamp',
    'pcm_first_ms': 'timestamp',
    'record_file': 'audio_file',
    'record_path': 'audio_file',
    'user_wav': 'audio_file',
    RESULT_AUDIO_ARCHIVE_KEY: 'audio_file',
    RESULT_AUDIO_RESPONSE_KEY: 'audio_file',
    'wav_path': 'audio_file',
    'question': 'text',
    'answer': 'text',
    'success': 'boolean',
    'message': 'text',
}
