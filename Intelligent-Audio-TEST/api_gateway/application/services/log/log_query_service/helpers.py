# -*- coding: utf-8 -*-
"""日志查询的纯转换函数（从 log_query_service.py 拆出，行为不变）。"""
from __future__ import annotations

from datetime import datetime, timezone

from api_gateway.schemas.log import LogItem


def _to_iso_utc(value):
    """datetime → ISO-8601 UTC 字符串（'Z' 后缀）；非 datetime / None 原样返回。

    INT-786：归档清单 archivedAt 对齐前端 LogArchiveItem（ISO 字符串）。
    本地模拟器可能返回 naive datetime（无 tzinfo），统一按 UTC 处理。
    """
    if value is None or isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace('+00:00', 'Z')


def _to_log_item(log: dict) -> LogItem:
    """dict（DB 行或业务文件条目）→ LogItem。

    INT-838：读侧响应补带操作人 user_id——DB 行取 created_by_user_id
    （_log_po_to_dict 输出），业务文件条目取 user_id（JSONL 行新字段）。
    """
    return LogItem(
        id=log.get('id'),
        time=log.get('time') or '',
        level=log.get('level') or '',
        category=log.get('category') or '',
        module=log.get('module') or '',
        source=log.get('source') or '',
        content=log.get('content') or '',
        mark=log.get('mark'),
        device_id=log.get('device_id'),
        task_id=log.get('task_id'),
        api_id=log.get('api_id'),
        test_case_id=log.get('test_case_id'),
        thread_id=log.get('thread_id'),
        algorithm_type=log.get('algorithm_type'),
        user_id=log.get('user_id', log.get('created_by_user_id')),
    )


_EXPORT_COLUMNS = ['ID', 'Time', 'Level', 'Module', 'Content', 'Mark']


def _to_export_row(log: dict) -> tuple:
    """导出行（紧凑元组，与 _EXPORT_COLUMNS 一一对应）。

    INT-1812 返工：导出可能命中 30 万级行，用元组而不是 LogItem / 字典列表，
    避免把整个结果集物化成 pydantic 模型（实测 30 万行 LogItem 峰值 +1GB）。
    """
    return (
        log.get('id'),
        log.get('time') or '',
        log.get('level') or '',
        log.get('module') or '',
        log.get('content') or '',
        log.get('mark') or '',
    )


def _parse_log_time(text):
    """日志时间文本 → epoch 秒；不可解析返回 -inf（视为最旧）。

    文件侧时间格式为 `YYYY-MM-DD HH:MM:SS.ffffff`（写入侧固定 strftime），
    legacy DB 行是 `datetime.isoformat()`（'T' 分隔）——直接按字符串比较会让
    同日 DB 行整体排到文件行之前（'T' > ' '），因此统一解析成 epoch 再比。
    """
    if not text:
        return float('-inf')
    try:
        moment = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return float('-inf')
    if moment.tzinfo is not None:
        moment = moment.replace(tzinfo=None)
    return moment.timestamp()
