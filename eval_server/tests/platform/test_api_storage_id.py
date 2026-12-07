# -*- coding: utf-8 -*-
import os
from app.controllers.api import _storage_id


def test_storage_id_accepts_int_and_unsafe_paths():
    assert _storage_id(339, None, 'task_x') == os.path.join('339', 'task_x')
    assert _storage_id('339', None, 'task_x') == os.path.join('339', 'task_x')
    # 无有效 task_id 且无 fallback → 随机段，非空
    assert _storage_id('../secret', 'task_abc') != ''
    assert _storage_id(None, '') != ''


def test_storage_id_nested_by_task_case_and_eval_task():
    # 任务/用例/评估任务三级隔离：同一用例的多维度评估互不覆盖
    assert _storage_id(407, '444fe803-aa11', 'task_x') == os.path.join(
        '407', '444fe803-aa11', 'task_x')
    # 用例 id 缺失 → 回退到 任务/评估任务 目录
    assert _storage_id(407, None, 'task_x') == os.path.join('407', 'task_x')
    # 用例 id 非法（路径分隔符）→ 回退到 任务/评估任务 目录
    assert _storage_id(407, 'a/b', 'task_x') == os.path.join('407', 'task_x')
    # 任务 id 非法 → 丢弃任务段，保留用例与评估任务段
    assert _storage_id('../secret', '444fe803', 'task_abc') == os.path.join(
        '444fe803', 'task_abc')
