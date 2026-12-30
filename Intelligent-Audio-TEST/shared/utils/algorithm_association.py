# -*- coding: utf-8 -*-
"""算法关联必选守卫（服务端）与算法存在性校验（1b63be8a9 评审 P1 修复）。

统一口径（前后端一致）：
- 新增对象（设备 / 测试用例 / 评估主维度 / 音频 URL 导入等）必须关联算法；
  缺失或空值返回 400，文案同时包含字段名与可操作提示。
- 部分更新（PUT/PATCH）未携带关联算法字段时保持原值（兼容存量数据）；一旦
  携带且为空串/空数组同样返回 400，不允许清空已有对象的算法关联。
- 导入类接口统一缺省策略：
  1. 行级 ``algorithm_type`` 优先；
  2. 行内缺失时取请求级 ``default_algorithm_type``；
  3. 最终仍缺失：单文件导入整包返回 400（明确提示两个字段名），逐行导入按
     上行级错误或请求级 400（见对应导入服务注释与契约说明）。
  所有最终使用的算法类型都会做存在性校验。
- 算法存在性以共享库 ``algorithm_definitions`` 表（未软删）为准。仅当算法表
  尚未初始化（最小化单测 SQLite 未建该表）或表空（无任何未软删算法）时返回
  ``None`` 降级放行（fail-open），仅保留必选校验；数据库连接失败/瞬断等其它
  异常不再静默放行：记录含原始异常的错误日志并抛出
  ``AlgorithmExistenceCheckError``，调用方映射为业务码 503 并返回清晰文案。
  生产库表恒存在，未知算法按 400 拒绝。
- 503 的 HTTP 状态口径：网关侧直接校验路径（设备/用例/音频 URL/评估维度导入
  的 gateway service）返回 HTTP 503；经既有网关 ACL 透传的服务侧 code=503
  （如 TaskCommandService 等对非 403/404 走 ``error_response(..., code=code)``，
  默认 ``http_code=400``）HTTP 状态可能仍为 400，业务码保留 503。前端以响应
  ``message`` 为准展示错误，不依赖 HTTP 状态码区分。
"""
import logging
import re
from typing import Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

ALGORITHM_EXISTENCE_UNAVAILABLE_MESSAGE = (
    '算法存在性校验暂不可用：查询算法定义失败，请稍后重试')
ALGORITHM_EXISTENCE_UNAVAILABLE_CODE = 503

# 表缺失错误特征（仅识别「algorithm_definitions 表本身不存在」，避免列缺失等
# 含表名的其它错误被误判为 fail-open）；优先按异常类型/SQLSTATE 判断，文案
# 正则兜底 SQLite / PostgreSQL / MySQL 常见表缺失提示。
_ALGORITHM_TABLE_MISSING_PATTERNS = (
    # SQLite: no such table: algorithm_definitions
    re.compile(
        r'no such table:\s*["\'`\[]?(?:[a-z0-9_"]+\.)?algorithm_definitions\b'),
    # PostgreSQL: relation "algorithm_definitions" does not exist（可带 schema）
    re.compile(
        r'relation\s+["\'`]?(?:[a-z0-9_"]+\.)?algorithm_definitions'
        r'["\'`]?\s+does not exist'),
    # SQLAlchemy / MySQL: table 'db.algorithm_definitions' doesn't exist 等
    re.compile(
        r'table\s+["\'`\[]?[^"\'\`\]\n,;]*algorithm_definitions'
        r'[^"\'\`\]\n,;]*["\'`\]]?\s+(?:does not exist|doesn\'t exist)'),
    # MySQL: unknown table 'algorithm_definitions'
    re.compile(
        r'unknown table\s+["\'`]?(?:[a-z0-9_]+\.)?algorithm_definitions\b'),
    # 其它驱动: table or view not found: algorithm_definitions
    re.compile(r'table or view not found\b[^;\n]*algorithm_definitions\b'),
)
_TABLE_MISSING_SQLSTATES = frozenset({'42P01'})  # PostgreSQL undefined_table
_TABLE_MISSING_MYSQL_ERRNO = 1146


class AlgorithmExistenceCheckError(RuntimeError):
    """算法存在性校验无法完成（算法表连接失败/瞬断等数据库异常）。

    共享库已记录含原始异常的错误日志；调用方应映射为业务码 503（或 500）并
    透出清晰文案，不得静默放行。经网关既有 ACL 透传时 HTTP 状态可能仍为
    400（业务码保留 503），前端以响应 message 为准。
    """

    code = ALGORITHM_EXISTENCE_UNAVAILABLE_CODE

    def __init__(self, cause: Optional[Exception] = None,
                 message: str = ALGORITHM_EXISTENCE_UNAVAILABLE_MESSAGE):
        super().__init__(message)
        self.cause = cause


def _is_algorithm_table_missing(exc: Exception) -> bool:
    """判断异常是否为「algorithm_definitions 表缺失」（仅此场景允许 fail-open）。

    优先看异常链上的表缺失类型/SQLSTATE/MySQL errno；文案兜底只匹配明确
    「表缺失」句式，避免列缺失等含表名的其它错误被误判放行。
    """
    chain = [exc]
    orig = getattr(exc, 'orig', None)
    if orig is not None and orig is not exc:
        chain.append(orig)
    for err in chain:
        cls_name = type(err).__name__.lower()
        if 'undefinedtable' in cls_name or 'undefined_table' in cls_name:
            return True
        for attr in ('pgcode', 'sqlstate'):
            code = getattr(err, attr, None)
            if code and str(code).upper() in _TABLE_MISSING_SQLSTATES:
                return True
        args = getattr(err, 'args', ()) or ()
        if args and args[0] == _TABLE_MISSING_MYSQL_ERRNO:
            return True
    message = ' '.join(str(err) for err in chain).lower()
    if 'algorithm_definitions' not in message:
        return False
    return any(pattern.search(message) for pattern in _ALGORITHM_TABLE_MISSING_PATTERNS)


def normalize_algorithm_type(value) -> Optional[str]:
    """归一算法类型：非字符串或空串返回 None，其余去首尾空白。"""
    if value is None or not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def required_algorithm_error(field_name: str, action: str = '继续操作',
                             *, empty: bool = False) -> str:
    """算法关联缺失/为空的统一 400 文案（含字段名与可操作提示）。"""
    if empty:
        return (
            f'{field_name} 不能为空：{action}前必须关联至少一个算法，'
            '请先选择算法后重试')
    return (
        f'缺少 {field_name}：{action}前必须关联算法，'
        '请先选择算法后重试')


def algorithm_definition_exists(algorithm_type: str) -> Optional[bool]:
    """查询算法定义是否存在（未软删）。

    Returns:
        True 存在；False 明确不存在；None 无法核验——仅限算法表缺失/空表
        （最小化单测环境）时 fail-open。

    Raises:
        AlgorithmExistenceCheckError: 数据库连接失败/瞬断等异常（已记录含原始
            异常的错误日志），调用方不得静默放行。
    """
    name = normalize_algorithm_type(algorithm_type)
    if not name:
        return False
    try:
        from sqlalchemy import text
        from shared.models.database import get_engine

        engine = get_engine()
        if engine is None:
            logger.warning(
                "算法定义查询引擎未初始化（无数据库连接），跳过算法存在性校验（fail-open）: %s",
                name)
            return None
        with engine.connect() as conn:
            # 算法表存在但未初始化（无任何未软删算法，常见于最小化单测共享 SQLite
            # 残留空表）时视为「无法核验」fail-open；生产库有算法定义后严格校验。
            any_row = conn.execute(
                text(
                    'SELECT 1 FROM algorithm_definitions '
                    'WHERE deleted = :deleted LIMIT 1'
                ),
                {'deleted': False},
            ).first()
            if any_row is None:
                return None
            row = conn.execute(
                text(
                    'SELECT 1 FROM algorithm_definitions '
                    'WHERE type = :algo AND deleted = :deleted LIMIT 1'
                ),
                {'algo': name, 'deleted': False},
            ).first()
        return row is not None
    except Exception as exc:
        if _is_algorithm_table_missing(exc):
            # 表尚未创建（最小化单测 / 未迁移环境）：无法核验时 fail-open
            logger.warning(
                "算法定义表 algorithm_definitions 缺失，跳过算法存在性校验（fail-open）: %s",
                name)
            return None
        # 连接失败/瞬断等数据库异常：记录原始异常并拒绝放行，由调用方映射 503
        logger.error(
            "查询算法定义失败（algorithm_definitions），拒绝放行算法存在性校验: "
            "algorithm_type=%s, error=%r",
            name, exc, exc_info=True)
        raise AlgorithmExistenceCheckError(cause=exc) from exc


def validate_algorithm_type_exists(algorithm_type, field_name: str = 'algorithm_type',
                                   action: str = '继续操作') -> Optional[str]:
    """校验单个算法类型存在；返回错误文案或 None。

    Raises:
        AlgorithmExistenceCheckError: 算法存在性无法核验（数据库异常），调用方
            需映射为 503 并返回清晰文案。
    """
    normalized = normalize_algorithm_type(algorithm_type)
    if not normalized:
        return required_algorithm_error(field_name, action)
    if algorithm_definition_exists(normalized) is False:
        return (
            f'{field_name}「{normalized}」不存在：请选择有效算法后再{action}')
    return None


def validate_algorithm_types_exist(values: Iterable, field_name: str,
                                   action: str = '继续操作') -> Tuple[List[str], Optional[str]]:
    """校验算法类型列表（非空、非空字符串、存在性）。

    Returns:
        (归一后的列表, 错误文案或 None)

    Raises:
        AlgorithmExistenceCheckError: 算法存在性无法核验（数据库异常），调用方
            需映射为 503 并返回清晰文案。
    """
    normalized: List[str] = []
    if isinstance(values, (str, bytes)) or values is None:
        if values is None:
            return [], required_algorithm_error(field_name, action, empty=True)
        return [], (
            f'{field_name} 必须为非空字符串数组：请选择有效算法后再{action}')
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            return [], (
                f'{field_name} 必须为非空字符串数组：请选择有效算法后再{action}')
        normalized.append(raw.strip())
    if not normalized:
        return [], required_algorithm_error(field_name, action, empty=True)

    missing: List[str] = []
    for item in normalized:
        if algorithm_definition_exists(item) is False:
            missing.append(item)
    if missing:
        return normalized, (
            f"{field_name} 包含不存在的算法「{'、'.join(missing)}」："
            f'请选择有效算法后再{action}')
    return normalized, None
