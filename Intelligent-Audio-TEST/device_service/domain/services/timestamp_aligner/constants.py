"""时间戳对齐常量"""

# 对齐常量
MAX_ALIGNMENT_OFFSET = 30.0
MIN_OVERLAP_THRESHOLD = 0.5
MAX_CANDIDATE_PAIRS = 100
MIN_GAP_MATCH_TOLERANCE = 0.5
GAP_PATTERN_MIN_SEGMENTS = 3
MIN_REF_START_TIME = -0.5
MIN_TEXT_SIMILARITY = 0.3
MIN_CONTENT_MATCH_PAIRS = 2
CONTENT_ALIGNMENT_SKIP_PENALTY = -0.1
CONTENT_ALIGNMENT_CONFIDENCE_THRESHOLD = 0.4
CONTENT_OUTLIER_OFFSET_THRESHOLD = 2.0

# 渐进漂移建模：按参考时间分箱构建 offset(t) 曲线
# 设备/播放时钟随音频时长渐进漂移，单一常量偏移会随播放时长累积误差；
# 按参考时间分箱拟合 offset(t)，片段按自身参考时间插值取偏移。
# 分箱最小 10s（避免短时抖动被拆成伪漂移），控制点最多 30 个（箱宽随跨度自适应放大）。
DRIFT_MIN_BIN_SECONDS = 10.0
DRIFT_MAX_CONTROL_POINTS = 30
# 有条件启用：匹配对需满足时间跨度、线性相关性、拟合优度门限，否则回退全局常量偏移
DRIFT_MIN_TIME_SPAN = 5.0
DRIFT_MIN_CORRELATION = 0.7
DRIFT_MIN_R_SQUARED = 0.8
# 至少需要覆盖 2 个时间箱才认为存在可建模的渐进漂移，否则退化为常量偏移
MIN_DRIFT_BINS = 2
