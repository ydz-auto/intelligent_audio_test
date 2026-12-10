# -*- coding: utf-8 -*-
"""分析提示词组装：把执行/评估/任务数据裁剪成模型输入。

原则：只放事实与统计，不做结论；控制单条字段长度，避免大报文撑爆上下文。
"""
import json
from typing import Any, Dict, Iterable, List

from analysis_service.config.config import Config

_MAX_TEXT = 600
# algorithm_result 含 rounds/timeline，2000 字符会截掉 timeline 轮次（音频时长对账要用）
_MAX_ALGO_JSON = 6000


def _clip(value: Any, limit: int = _MAX_TEXT) -> str:
    text = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, default=str)
    text = (text or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f'…（截断，原长 {len(text)}）'


def _summarize_logs(logs: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
    rows = []
    for item in list(logs)[:int(Config.LOG_MAX_ROWS)]:
        rows.append({
            'time': str(item.get('time') or ''),
            'level': str(item.get('level') or ''),
            'module': str(item.get('module') or ''),
            'device_id': item.get('device_id') or 0,
            'content': _clip(item.get('content') or '', 400),
        })
    return rows


def _summarize_result(result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'result_id': result.get('id') or result.get('result_id'),
        'device_id': result.get('device_id'),
        'device_name': result.get('device_name'),
        'api_id': result.get('api_id'),
        'api_name': result.get('api_name'),
        'result_type': result.get('result_type'),
        'execution_status': result.get('execution_status'),
        'response_time': result.get('response_time'),
        'error_message': _clip(result.get('error_message') or '', 400),
        'algorithm_result': _clip(
            result.get('algorithm_result') or {}, _MAX_ALGO_JSON),
        'asr_result': _clip(result.get('asr_result') or '', 400),
        'translation_result': _clip(result.get('translation_result') or '', 400),
    }


def _messages(system_prompt: str, user_payload: Dict[str, Any]) -> List[Dict[str, str]]:
    return [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': json.dumps(
            user_payload, ensure_ascii=False, indent=2, default=str)},
    ]


def build_case_execution_messages(*, system_prompt: str,
                                  task: Dict[str, Any], case_name: str,
                                  results: List[Dict[str, Any]],
                                  logs: List[Dict[str, Any]],
                                  logs_source: str = 'none') -> List[Dict[str, str]]:
    payload = {
        'scope': 'case_execution',
        'task_id': task.get('id'),
        'task_name': task.get('name'),
        'algorithm_type': task.get('algorithm_type'),
        'case_name': case_name,
        'results': [_summarize_result(r)
                    for r in results[:int(Config.MAX_RESULTS)]],
        'logs': _summarize_logs(logs),
        # db=数据库日志行；file=业务日志文件兜底；none=两种来源都没取到
        'logs_source': logs_source,
    }
    return _messages(system_prompt, payload)


def build_case_evaluation_messages(*, system_prompt: str,
                                   task: Dict[str, Any], case_name: str,
                                   results: List[Dict[str, Any]],
                                   dimension_map: Dict[int, List[Dict[str, Any]]],
                                   logs: List[Dict[str, Any]],
                                   logs_source: str = 'none') -> List[Dict[str, str]]:
    dimensions = []
    scores: List[float] = []
    for result in results[:int(Config.MAX_RESULTS)]:
        rid = int(result.get('id') or result.get('result_id') or 0)
        for dim in dimension_map.get(rid, []):
            score = dim.get('score')
            try:
                if score is not None:
                    scores.append(float(score))
            except (TypeError, ValueError):
                pass
            dimensions.append({
                'result_id': rid,
                'device_name': result.get('device_name'),
                'api_name': result.get('api_name'),
                'round_number': dim.get('round_number'),
                'dimension_name': dim.get('dimension_name'),
                'score': score,
                'dimension_value': dim.get('dimension_value'),
                'evaluation_status': dim.get('evaluation_status'),
                'status': dim.get('status'),
                'error_message': _clip(dim.get('error_message') or '', 300),
                'reasoning': _clip(
                    (dim.get('api_raw_response') or {}).get('reasoning')
                    if isinstance(dim.get('api_raw_response'), dict) else '', 600),
            })
    payload = {
        'scope': 'case_evaluation',
        'task_id': task.get('id'),
        'task_name': task.get('name'),
        'algorithm_type': task.get('algorithm_type'),
        'case_name': case_name,
        'score_stats': {
            'count': len(scores),
            'min': min(scores) if scores else None,
            'max': max(scores) if scores else None,
            'avg': round(sum(scores) / len(scores), 4) if scores else None,
        },
        'dimensions': dimensions,
        'logs': _summarize_logs(logs),
        'logs_source': logs_source,
    }
    return _messages(system_prompt, payload)


def build_task_messages(*, system_prompt: str, task: Dict[str, Any],
                        task_cases: List[Dict[str, Any]],
                        results: List[Dict[str, Any]],
                        dimension_map: Dict[int, List[Dict[str, Any]]],
                        case_analyses: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    case_agg: Dict[str, Dict[str, Any]] = {}
    result_case: Dict[int, str] = {}
    for result in results:
        rid = int(result.get('id') or result.get('result_id') or 0)
        case_id = str(result.get('test_case_id') or '')
        result_case[rid] = case_id
        bucket = case_agg.setdefault(case_id, {
            'test_case_id': case_id, 'total': 0, 'failed': 0,
            'response_times': [], 'errors': []})
        bucket['total'] += 1
        if str(result.get('execution_status') or '') == 'failed':
            bucket['failed'] += 1
            if result.get('error_message'):
                bucket['errors'].append(_clip(result.get('error_message'), 200))
        try:
            bucket['response_times'].append(int(result.get('response_time') or 0))
        except (TypeError, ValueError):
            pass

    case_status = {str(c.get('test_case_id') or ''): c for c in task_cases}
    cases = []
    for case_id, bucket in list(case_agg.items())[:int(Config.MAX_RESULTS)]:
        meta = case_status.get(case_id) or {}
        times = bucket.pop('response_times') or [0]
        bucket.update({
            'case_name': meta.get('case_name') or meta.get('name'),
            'execution_status': meta.get('execution_status'),
            'evaluation_status': meta.get('evaluation_status'),
            'avg_response_time': int(sum(times) / len(times)),
            'max_response_time': max(times),
        })
        cases.append(bucket)

    dim_scores: Dict[str, List[float]] = {}
    for rid, items in dimension_map.items():
        case_id = result_case.get(int(rid), '')
        for item in items:
            name = str(item.get('dimension_name') or '')
            score = item.get('score')
            try:
                if name and score is not None:
                    dim_scores.setdefault(name, []).append(float(score))
            except (TypeError, ValueError):
                continue

    dimension_stats = [
        {'dimension_name': name, 'count': len(values),
         'avg': round(sum(values) / len(values), 4),
         'min': min(values)}
        for name, values in dim_scores.items()
    ]

    payload = {
        'scope': 'task',
        'task': {
            'id': task.get('id'),
            'name': task.get('name'),
            'status': task.get('status'),
            'algorithm_type': task.get('algorithm_type'),
            'total_cases': task.get('total_cases'),
            'completed_cases': task.get('completed_cases'),
            'failed_cases': task.get('failed_cases'),
            'config': task.get('config') or {},
        },
        'cases': cases,
        'dimension_stats': dimension_stats,
        'case_analyses': case_analyses[:int(Config.MAX_RESULTS)],
    }
    return _messages(system_prompt, payload)
