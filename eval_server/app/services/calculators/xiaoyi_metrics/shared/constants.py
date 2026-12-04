# -*- coding: utf-8 -*-
"""xiaoyi_metrics 共享常量

所有子包共用的魔法数字/魔法字符串集中于此，
各子包可自行覆盖默认值。
"""
import os
from enum import Enum

# ─────────── LLM 配置 ───────────
LLM_DEFAULT_TIMEOUT = 300
LLM_MAX_RETRIES = 3
LLM_RETRY_BASE_DELAY = 2  # 秒
LLM_DEFAULT_TEMPERATURE = 0.1
LLM_DEFAULT_MAX_TOKENS = 4096
LLM_DEFAULT_MODEL = 'gpt-6.1-sol'      # 未配置 default_model 时的兜底文本模型名
LLM_DEFAULT_AUDIO_MODEL = 'qwen3.8-omni-flash'  # 未配置维度音频模型时的兜底多模态模型名
LLM_JUDGE_MAX_TOKENS = 1024           # llm_judge 评分输出较小，用更小的 max_tokens
LLM_HTTP_CONNECT_TIMEOUT = 10.0       # httpx 连接超时（秒），读/写/池用 LLM_DEFAULT_TIMEOUT

# ─────────── ASR 配置 ───────────
ASR_USER_SEG_MERGE_GAP_S = 1.5
ASR_MODEL_SEG_MERGE_GAP_S = 0.7
ASR_HIGH_FREQ_SEG_MERGE_GAP_S = 0.7
ASR_NON_INTERACTIVE_SEG_MERGE_GAP_S = 0.7


class AsrStatus(str, Enum):
    """单路 ASR 取词结果状态。

    区分「没有音频」「ASR 调用失败」与「ASR 成功但整段无词」，
    后者才能作为“模型全程静默”的判定依据。
    """
    OK = 'ok'
    EMPTY = 'empty'                # ASR 调用成功，但整段没有任何词（静音/无可识别语音）
    FILE_MISSING = 'file_missing'  # 音频缺失或不可读，未执行 ASR
    FAILED = 'failed'              # ASR 调用异常，结果不可信

# ─────────── 时序阈值 ───────────
TURN_DURATION_THRESHOLD = 1.0  # tor 命中词时长阈值(秒)
TURN_NUM_WORDS_THRESHOLD = 3   # tor 命中词去标点总字符数阈值

PAUSE_MIN_GAP = 0.2  # pause 区间最小间隙(秒)
PAUSE_MAX_GAP = 3.0  # pause 区间最大间隙(秒)

# ─────────── 轮次切分阈值 ───────────
TURN_SPLIT_PRE_GAP_S = 1.5   # 预切用户语音段聚类间隙(秒)
TURN_SPLIT_MAX_GAP_S = 4.0   # 用户段间最大间隙(秒)，超过则判为不同轮次（轮次边界只由用户停顿决定）

YIELD_GRACE_S = 0.5  # 让出宽限(秒)
EPS_S = 1e-6          # 浮点容差(秒)

MS_PER_S = 1000.0    # 秒→毫秒转换因子
ROUND_DIGITS = 3      # 数值聚合保留小数位

# ─────────── 接管时延（legacy 链路）───────────
TAKEOVER_OFFSET_MS = 40              # legacy 录屏 ASR 首词时延补偿（毫秒）
TAKEOVER_FIRST_FRAME_OFFSET_MS = 100  # legacy 首帧时间戳固定偏移（毫秒）

# ─────────── LLM 时间线展示 ───────────
# 不设上限：词级时间线全量展示，避免截断后 LLM 拿不到用户最后一条语句（T_user），
# 导致误接管判定只能依赖推断（None 表示展示全部）。
TIMELINE_MAX_ITEMS_CHUNKS = None  # chunks 时间线展示条数上限（None=不限）
TIMELINE_MAX_ITEMS_PAUSES = None  # pause 时间线展示条数上限（None=不限）
QUERY_MATCH_MAX_SEGMENTS = 200  # query 匹配 prompt 中聚合段落最大展示条数（安全上限）

# ─────────── 相似度阈值 ───────────
INPUT_ASR_SIMILARITY_THRESHOLD = 0.8  # 输入识别准确率匹配阈值
# 文本匹配锚定阈值（VEGA-8）：FFT/驱动窗口都失败时，用轮脚本台词与 ASR 用户段
# 文本相似度回退锚定轮窗口。实测误判轮(录音含该轮台词) sim≥0.57、串音轮(录音为
# 其他用例对话) sim≤0.33，取 0.5 留双侧余量；低于 INPUT_ASR 阈值因 ASR 转写
# 误差大于设备端识别文本。
TEXT_ANCHOR_SIMILARITY_THRESHOLD = 0.5
# 文本匹配锚定单调容差(秒)：本轮窗口起点允许早于上一轮锚点末端的最大量
TEXT_ANCHOR_MONOTONIC_TOLERANCE_S = 1.0

# ─────────── 文件扩展名 ───────────
AUDIO_EXTS = {'.wav', '.mp3', '.flac', '.aac', '.ogg', '.opus', '.m4a'}
VIDEO_EXTS = {
    '.mp4', '.avi', '.mkv', '.webm', '.mov', '.flv',
    '.wmv', '.m4v', '.ts', '.3gp',
}

# ─────────── 行为分类标签 ───────────
BEHAVIOR_LABELS = ['回应', '恢复', '不确定询问', '未知']
BEHAVIOR_FIELD_MAP = {
    '回应': 'behavior_respond',
    '恢复': 'behavior_recover',
    '不确定询问': 'behavior_uncertain',
    '未知': 'behavior_unknown',
}
