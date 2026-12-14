# -*- coding: utf-8 -*-
"""interruption_metrics 维度组强制合并单测。

同一用例的打断维度会按 body_template 拆成「行为数量组 / 评分组 / 时延组」，
但 eval_server 对每个任务都会完整跑一次 ASR + 全时间线 LLM。若不合并，
同一份音频会被重复评估最多 3 次（任务 541 吞吐根因）。
"""
import os

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from evaluation_service.infrastructure.evaluation_api.task_dispatcher import TaskDispatcherMixin


def _dim(dim_id, name, body, *, category=2, algorithm='voice_llm',
         task_type='interruption_metrics', dim_type='main', parent=None):
    return {
        'id': dim_id,
        'name': name,
        'dimension_type': dim_type,
        'parent_dimension_id': parent,
        'task_type_code': task_type,
        'parent_task_type_code': None,
        'category_id': category,
        'algorithm_type': algorithm,
        'api_settings': {'body_template': body},
    }


def _groups(*dim_groups):
    """dim_groups: list[list[dim]] -> {(endpoint, parent_id): [(dim, result_id)]}"""
    result = {}
    for idx, dims in enumerate(dim_groups):
        result[('http://eval:18888', 100 + idx)] = [
            (dim, dim['id'] * 10) for dim in dims
        ]
    return result


_BODY_BEHAVIOR = {'ai_wav': '{{ai_wav}}', 'user_wav': '{{user_wav}}',
                  'rounds': [{'user_wav': '{{user_wav}}', 'ai_wav': '{{ai_wav}}'}]}
_BODY_SCORE = {'user_wav': '{{user_wav}}', 'ai_wav': '{{ai_wav}}',
               'user_asr': '{{user_asr}}', 'model_asr': '{{model_asr}}',
               'rounds': [{'user_wav': '{{user_wav}}', 'ai_wav': '{{ai_wav}}',
                           'query': '{{query}}', 'is_return_to_topic': '{{is_return_to_topic}}'}]}
_BODY_LATENCY = {'ai_wav': '{{ai_wav}}', 'user_wav': '{{user_wav}}',
                 'user_seg_merge_gap_s': '{{user_seg_merge_gap_s}}',
                 'rounds': [{'user_wav': '{{user_wav}}'}]}


def _interruption_groups(category=2, algorithm='voice_llm'):
    behavior = [_dim(i, f'行为{i}', _BODY_BEHAVIOR, category=category,
                     algorithm=algorithm) for i in range(57, 65)]
    score = [_dim(i, f'评分{i}', _BODY_SCORE, category=category,
                  algorithm=algorithm) for i in range(65, 68)]
    latency = [_dim(68, '打断时延', _BODY_LATENCY, category=category,
                    algorithm=algorithm)]
    subs = [_dim(i, f'时延{i}', _BODY_SCORE, category=category,
                 algorithm=algorithm, dim_type='sub', parent=68)
            for i in range(69, 72)]
    return _groups(behavior, score, latency + subs)


def test_interruption_groups_merged_into_one():
    """3 个 body_template 不同的打断组 → 合并成 1 组（15 维全保留）"""
    merged = TaskDispatcherMixin._merge_dimension_groups(_interruption_groups())

    assert len(merged) == 1
    items = list(merged.values())[0]
    assert len(items) == 15
    assert {dim['name'] for dim, _ in items} >= {'打断时延', '行为57', '评分65'}


def test_interruption_different_category_not_merged():
    """不同 category 不合并（避免跨分类误合并）"""
    groups = {}
    groups.update(_interruption_groups(category=2))
    for key, items in _interruption_groups(category=3).items():
        groups[(key[0], key[1] + 100)] = items

    merged = TaskDispatcherMixin._merge_dimension_groups(groups)

    assert len(merged) == 2


def test_interruption_different_algorithm_not_merged():
    """不同算法不合并（输出声明/参数作用域不同）"""
    groups = {}
    groups.update(_interruption_groups(algorithm='voice_llm'))
    for key, items in _interruption_groups(algorithm='other_algo').items():
        groups[(key[0], key[1] + 100)] = items

    merged = TaskDispatcherMixin._merge_dimension_groups(groups)

    assert len(merged) == 2


def test_other_task_type_keeps_signature_semantics():
    """非 interruption_metrics：body_template 不同仍保持不合并（原语义）"""
    group_a = [_dim(1, 'turn-a', _BODY_BEHAVIOR, task_type='turn_eval')]
    group_b = [_dim(2, 'turn-b', _BODY_SCORE, task_type='turn_eval')]

    merged = TaskDispatcherMixin._merge_dimension_groups(_groups(group_a, group_b))

    assert len(merged) == 2
