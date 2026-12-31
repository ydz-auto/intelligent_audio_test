# -*- coding: utf-8 -*-
"""用例批量动作结果载体。

历史 handler 只返回 message 字符串（响应 data 恒为 None）。需要返回结构化
计数的 handler 返回 ``BatchSuccess(message, data)``，由
``TestCaseBatchService.batch_action`` 统一组装成功响应，保持原 message 与
成功信封结构向后兼容。

结构化计数范围：仅 delete / restore / move_to_group 返回结构化计数
（data.deleted_count / restored_count / moved_count + skipped_count）；
其余 action（copy / update_* / tags / auto_generate_name / refresh_reference）
暂不返回结构化计数，data 保持 null。
"""
from __future__ import annotations

from typing import Any, Optional


class BatchSuccess:
    """批量动作成功结果（携带可选结构化 data）。"""

    __slots__ = ('message', 'data')

    def __init__(self, message: str, data: Optional[Any] = None):
        self.message = message
        self.data = data
