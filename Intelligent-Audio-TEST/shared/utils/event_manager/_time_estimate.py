# -*- coding: utf-8 -*-
"""任务时间预估（EventManager 实时进度估算）。

模型分两层，全部系数可配（环境变量 `TIME_ESTIMATE_*` 覆盖，代码内不散落魔法数字）：

1. **历史基准（首选）**：最近 N 个同类已完成任务的
   `actual_duration / total_cases` = 该并发下每用例墙钟耗时。
   - 用任务级 `actual_duration` 而不是逐条 `TaskCase.duration`：成功用例的
     `TaskCase.duration` 没有写入点（只有失败/异常路径写），恒为 0，历史基准
     因此从未生效；
   - 任务级时长在评估收敛后才落库，天然包含评估耗时；
   - 单次聚合查询，不再逐历史任务查 TaskCase（原实现 N+1）。
2. **公式兜底（无样本时）**：API / E2E 两条流程按配置系数估算。

口径约定：只对「执行进行中」的任务调用（详情/列表按 execution_status、
进度推送按 progress.execution_status 判定）；终态任务直接返回实际时长。
"""
import os
import time
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

from shared.models.database import create_db_session
from shared.utils.status_constants import TaskStatus

logger = logging.getLogger(__name__)


# ────────────────────────── 配置（env 可覆盖） ──────────────────────────

def _env_float(name: str, default: str) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: str) -> int:
    try:
        return int(float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return int(float(default))


# 预估结果缓存：详情读路径/进度推送高频求值，TTL 内复用上次结果
TIME_ESTIMATE_CACHE_TTL_SECONDS = _env_float('TIME_ESTIMATE_CACHE_TTL_SECONDS', '5')
TIME_ESTIMATE_CACHE_MAX_ENTRIES = _env_int('TIME_ESTIMATE_CACHE_MAX_ENTRIES', '512')

# 历史基准采样：最近 N 个同类已完成任务；样本用例数下限（不足则回退公式）
TIME_ESTIMATE_SAMPLE_TASK_LIMIT = _env_int('TIME_ESTIMATE_SAMPLE_TASK_LIMIT', '3')
TIME_ESTIMATE_MIN_SAMPLE_CASES = _env_int('TIME_ESTIMATE_MIN_SAMPLE_CASES', '5')

# 每用例预估下限（秒）：避免极端样本把预计完成时间算到「现在」
TIME_ESTIMATE_MIN_SECONDS_PER_CASE = _env_float('TIME_ESTIMATE_MIN_SECONDS_PER_CASE', '2')

# 无法取得用例数 / 预估异常时的兜底总时长（秒）
TIME_ESTIMATE_FALLBACK_SECONDS = _env_int('TIME_ESTIMATE_FALLBACK_SECONDS', '60')

# API 公式系数（秒）：无历史样本时兜底
TIME_ESTIMATE_API_HEALTH_CHECK_SECONDS = _env_float('TIME_ESTIMATE_API_HEALTH_CHECK_SECONDS', '2')
TIME_ESTIMATE_API_TASK_CREATE_SECONDS = _env_float('TIME_ESTIMATE_API_TASK_CREATE_SECONDS', '1')
TIME_ESTIMATE_API_STATUS_POLL_SECONDS = _env_float('TIME_ESTIMATE_API_STATUS_POLL_SECONDS', '0.5')
TIME_ESTIMATE_API_STATUS_POLLS_PER_TASK = _env_int('TIME_ESTIMATE_API_STATUS_POLLS_PER_TASK', '2')
TIME_ESTIMATE_API_RESULT_FETCH_SECONDS = _env_float('TIME_ESTIMATE_API_RESULT_FETCH_SECONDS', '1')
TIME_ESTIMATE_API_TASK_CLEANUP_SECONDS = _env_float('TIME_ESTIMATE_API_TASK_CLEANUP_SECONDS', '1')
TIME_ESTIMATE_API_DEFAULT_AUDIO_SECONDS = _env_float('TIME_ESTIMATE_API_DEFAULT_AUDIO_SECONDS', '3')

# E2E 公式系数（秒）：无历史样本时兜底
TIME_ESTIMATE_E2E_DEVICE_PREPROCESS_SECONDS = _env_float('TIME_ESTIMATE_E2E_DEVICE_PREPROCESS_SECONDS', '10')
TIME_ESTIMATE_E2E_PROMPT_AUDIO_SECONDS = _env_float('TIME_ESTIMATE_E2E_PROMPT_AUDIO_SECONDS', '20')
TIME_ESTIMATE_E2E_BACKGROUND_NOISE_SECONDS = _env_float('TIME_ESTIMATE_E2E_BACKGROUND_NOISE_SECONDS', '10')
TIME_ESTIMATE_E2E_DEVICE_POSTPROCESS_SECONDS = _env_float('TIME_ESTIMATE_E2E_DEVICE_POSTPROCESS_SECONDS', '10')
TIME_ESTIMATE_E2E_PER_CASE_DEVICE_SECONDS = _env_float('TIME_ESTIMATE_E2E_PER_CASE_DEVICE_SECONDS', '3')
TIME_ESTIMATE_E2E_SYSTEM_OVERHEAD_SECONDS = _env_float('TIME_ESTIMATE_E2E_SYSTEM_OVERHEAD_SECONDS', '1')
TIME_ESTIMATE_E2E_DEFAULT_AUDIO_SECONDS = _env_float('TIME_ESTIMATE_E2E_DEFAULT_AUDIO_SECONDS', '5')

# {task_id: (写入时刻, 预计总秒数)}，进程内缓存，不进任务日志
_time_estimate_cache = {}


def _session_query_exists(session, TaskCase, TaskModel, device_types):
    """按用例级 device_type 过滤历史任务的 EXISTS 条件（差异#2 收尾：取代 TaskModel.type 过滤）"""
    from sqlalchemy import exists
    return exists(
        session.query(TaskCase.id)
        .filter(TaskCase.task_id == TaskModel.id, TaskCase.device_type.in_(list(device_types)))
        .correlate(TaskModel)
    )


# ────────────────────────── 缓存 ──────────────────────────

def _cache_get_expected_total(task_id):
    """取 TTL 内的预计总时长缓存（秒），未命中或已过期返回 None。"""
    entry = _time_estimate_cache.get(task_id)
    if entry is None:
        return None
    cached_at, expected_total = entry
    if time.time() - cached_at >= TIME_ESTIMATE_CACHE_TTL_SECONDS:
        _time_estimate_cache.pop(task_id, None)
        return None
    return expected_total


def _cache_put_expected_total(task_id, expected_total):
    """写入预计总时长缓存，顺带清理过期项与超限条目（防长跑进程无界增长）。"""
    if len(_time_estimate_cache) >= TIME_ESTIMATE_CACHE_MAX_ENTRIES:
        now = time.time()
        expired_keys = [
            key for key, (cached_at, _) in _time_estimate_cache.items()
            if now - cached_at >= TIME_ESTIMATE_CACHE_TTL_SECONDS
        ]
        for key in expired_keys:
            _time_estimate_cache.pop(key, None)
        while len(_time_estimate_cache) >= TIME_ESTIMATE_CACHE_MAX_ENTRIES:
            _time_estimate_cache.pop(next(iter(_time_estimate_cache)))
    _time_estimate_cache[task_id] = (time.time(), expected_total)


# ────────────────────────── 历史基准 ──────────────────────────

def _historical_seconds_per_case(session, task, TaskCase, TaskModel, device_types) -> Optional[float]:
    """最近 N 个同类已完成任务的「每用例墙钟耗时」（秒）；样本不足返回 None。

    口径 = Σ actual_duration / Σ total_cases：
    - 避免依赖 TaskCase.duration（成功用例不写该列，历史分支形同虚设）；
    - actual_duration 在评估收敛后落库，已包含评估耗时；
    - 已按实际并发摊薄，调用方直接乘用例数即可，不再二次除并发。
    """
    rows = (
        session.query(TaskModel.id, TaskModel.actual_duration, TaskModel.total_cases)
        .filter(
            _session_query_exists(session, TaskCase, TaskModel, device_types),
            TaskModel.status == TaskStatus.COMPLETED,
            TaskModel.total_cases > 0,
            TaskModel.actual_duration > 0,
            TaskModel.id != task.id,
        )
        .order_by(TaskModel.completed_at.desc())
        .limit(TIME_ESTIMATE_SAMPLE_TASK_LIMIT)
        .all()
    )
    total_seconds = sum(int(row.actual_duration or 0) for row in rows)
    total_cases = sum(int(row.total_cases or 0) for row in rows)
    if total_cases < TIME_ESTIMATE_MIN_SAMPLE_CASES or total_seconds <= 0:
        return None
    return total_seconds / total_cases


# ────────────────────────── 音频时长 ──────────────────────────

def _fetch_audio_durations_via_grpc(audio_ids):
    """通过 gRPC GetAudiosByIds 批量获取音频时长

    Args:
        audio_ids: set/list of audio_id

    Returns:
        {audio_id: duration} 映射，gRPC 不可用时返回空 dict
    """
    if not audio_ids:
        return {}
    try:
        from shared.clients.grpc_clients import get_audio_config_service_stub
        from shared.proto import audio_service_pb2 as e2e_pb
        from shared.utils.grpc_json import loads as _loads
        stub = get_audio_config_service_stub()
        req = e2e_pb.GetAudiosByIdsRequest(
            audio_ids=','.join(str(aid) for aid in audio_ids)
        )
        resp = stub.GetAudiosByIds(req)
        result = {}
        if resp.success and resp.data:
            data = _loads(resp.data, {}) or {}
            for item in data.get('items', []):
                aid = item.get('id')
                if aid:
                    result[aid] = item.get('duration') or 0.0
        return result
    except Exception:
        return {}


def _sum_audio_seconds(session, task_id, TaskCase, TestCase) -> float:
    """本任务用例引用的音频总时长（秒），gRPC 不可用时返回 0。"""
    task_case_records = session.query(TaskCase).filter_by(task_id=task_id).all()
    audio_ids = set()
    for tc in task_case_records:
        test_case = session.query(TestCase).filter_by(id=tc.test_case_id).first()
        if test_case and test_case.config and 'audios' in test_case.config:
            for audio_cfg in test_case.config.get('audios', []):
                audio_id = audio_cfg.get('audio_id')
                if audio_id:
                    audio_ids.add(audio_id)
    durations = _fetch_audio_durations_via_grpc(audio_ids)
    total = 0.0
    for tc in task_case_records:
        test_case = session.query(TestCase).filter_by(id=tc.test_case_id).first()
        if test_case and test_case.config and 'audios' in test_case.config:
            for audio_cfg in test_case.config.get('audios', []):
                audio_id = audio_cfg.get('audio_id')
                if audio_id and audio_id in durations:
                    total += durations[audio_id]
    return total


# ────────────────────────── 无样本兜底公式 ──────────────────────────

def _api_formula_seconds(task, total_cases, api_count, audio_seconds) -> float:
    """API 任务流程估算：健康检查一次/API + 每用例每 API 的建单/轮询/取结果/清理。"""
    total_api_calls = total_cases * api_count
    per_call_seconds = (
        TIME_ESTIMATE_API_TASK_CREATE_SECONDS
        + TIME_ESTIMATE_API_STATUS_POLL_SECONDS * TIME_ESTIMATE_API_STATUS_POLLS_PER_TASK
        + TIME_ESTIMATE_API_RESULT_FETCH_SECONDS
        + TIME_ESTIMATE_API_TASK_CLEANUP_SECONDS
    )
    return (
        TIME_ESTIMATE_API_HEALTH_CHECK_SECONDS * api_count
        + per_call_seconds * total_api_calls
        + (audio_seconds or TIME_ESTIMATE_API_DEFAULT_AUDIO_SECONDS * total_cases)
    )


def _e2e_formula_seconds(task, total_cases, device_count, audio_seconds) -> float:
    """E2E 任务流程估算：设备级预处理/提示音/后处理各一次 + 每用例每设备操作。"""
    return (
        (audio_seconds or TIME_ESTIMATE_E2E_DEFAULT_AUDIO_SECONDS * total_cases)
        + TIME_ESTIMATE_E2E_DEVICE_PREPROCESS_SECONDS * device_count
        + TIME_ESTIMATE_E2E_PROMPT_AUDIO_SECONDS * device_count
        + TIME_ESTIMATE_E2E_BACKGROUND_NOISE_SECONDS
        + TIME_ESTIMATE_E2E_PER_CASE_DEVICE_SECONDS * total_cases * device_count
        + TIME_ESTIMATE_E2E_DEVICE_POSTPROCESS_SECONDS * device_count
        + TIME_ESTIMATE_E2E_SYSTEM_OVERHEAD_SECONDS * total_cases
    )


def _grpc_count(fetch, task_id) -> int:
    """按 gRPC 批量接口取关联项数量（不可用时 0）。"""
    try:
        resp = fetch(task_id)
    except Exception:
        return 0
    return len(resp.get('items', [])) if resp else 0


def _count_task_apis(task_id) -> int:
    """任务的 API 关联数（gRPC，惰性 import：shared 层不强制依赖 grpc 运行时）。"""
    from shared.clients.grpc_clients import get_task_apis
    return _grpc_count(get_task_apis, task_id)


def _count_task_devices(task_id) -> int:
    """任务的设备关联数（gRPC，惰性 import）。"""
    from shared.clients.grpc_clients import get_task_devices
    return _grpc_count(get_task_devices, task_id)


class TimeEstimateMixin:
    def calculate_time_estimate(self, task):
        """计算任务的时间预估。

        Args:
            task: Task ORM / 伪对象（需要 id / status / started_at / completed_at / updated_at）

        Returns:
            dict: expected_total_time（秒）、expected_complete_time（东八区墙钟串）
        """
        now = datetime.now(timezone(timedelta(hours=8)))

        # 预估过程日志一律走服务日志（logger.debug），不再写入任务日志流：本方法在
        # 详情读路径与进度推送中高频调用，落任务日志会让日志面板被预估日志刷屏。

        # 终态任务时长已定格：直接用实际时长，不再重跑历史画像/音频时长查询。
        if TaskStatus.is_terminal(getattr(task, 'status', None)):
            return self._terminal_time_estimate(task, now)

        # 运行中任务：TTL 内复用上次预估，避免详情轮询/进度推送重复全量重算。
        cached_expected_total = _cache_get_expected_total(task.id)
        if cached_expected_total is not None:
            logger.debug("任务 %s: 命中时间预估缓存，预计总时长=%s秒",
                         task.id, cached_expected_total)
            return {
                "expected_total_time": cached_expected_total,
                "expected_complete_time": (
                    now + timedelta(seconds=cached_expected_total)
                ).strftime("%Y-%m-%d %H:%M:%S"),
            }

        logger.debug("开始计算任务 %s 的时间预估", task.id)
        local_db_session = None
        try:
            # 独立 Session：本方法在任务执行线程内被 emit_progress 高频调用，
            # 复用 get_db_session() 的线程级 scoped session 后 close() 会把调用方
            # 仍持有的 ORM 对象 expunge 成脱管态（INT-40 同类缺陷）
            local_db_session = create_db_session()
            estimated_total_seconds = self._estimate_total_seconds(local_db_session, task)
        except Exception:
            logger.warning("任务 %s 时间预估失败，使用兜底值", task.id, exc_info=True)
            return {
                "expected_total_time": TIME_ESTIMATE_FALLBACK_SECONDS,
                "expected_complete_time": (
                    now + timedelta(seconds=TIME_ESTIMATE_FALLBACK_SECONDS)
                ).strftime("%Y-%m-%d %H:%M:%S"),
            }
        finally:
            if local_db_session is not None:
                try:
                    local_db_session.close()
                except Exception:
                    logger.warning("关闭数据库会话失败", exc_info=True)

        estimated_total_seconds = int(estimated_total_seconds)
        _cache_put_expected_total(task.id, estimated_total_seconds)
        return {
            "expected_total_time": estimated_total_seconds,
            "expected_complete_time": (
                now + timedelta(seconds=estimated_total_seconds)
            ).strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _estimate_total_seconds(self, session, task) -> float:
        """预计总时长（秒）：历史基准优先，无样本走 API/E2E 公式，最后夹下限。"""
        from shared.models.common_enums import DeviceType
        from task_service.infrastructure.persistence.models import TaskCase, TestCase

        total_cases = self._resolve_total_cases(task.id)
        logger.debug("任务 %s: 总用例数=%s", task.id, total_cases)
        if total_cases <= 0:
            # 用例数取不到时不能算成 0（预计完成时间会落在「现在」）
            return float(TIME_ESTIMATE_FALLBACK_SECONDS)

        # 差异#2 收尾：物理/API 分支由用例级 device_type 画像决定（取代 task.type）
        has_physical = session.query(TaskCase.id).filter(
            TaskCase.task_id == task.id,
            TaskCase.device_type == DeviceType.PHYSICAL.value,
        ).first() is not None
        device_types = (
            (DeviceType.PHYSICAL.value,) if has_physical
            else (DeviceType.HTTP_API.value, DeviceType.WEBSOCKET_API.value)
        )

        from task_service.infrastructure.persistence.models import Task as TaskModel
        per_case_seconds = _historical_seconds_per_case(
            session, task, TaskCase, TaskModel, device_types)
        if per_case_seconds is not None:
            estimated = per_case_seconds * total_cases
            logger.debug("任务 %s: 基于历史基准，每用例 %.2f 秒，总预估=%s秒",
                         task.id, per_case_seconds, estimated)
        else:
            audio_seconds = _sum_audio_seconds(session, task.id, TaskCase, TestCase)
            if has_physical:
                device_count = max(1, _count_task_devices(task.id))
                estimated = _e2e_formula_seconds(task, total_cases, device_count, audio_seconds)
                logger.debug("任务 %s: 基于 E2E 公式，设备数=%s，总预估=%s秒",
                             task.id, device_count, estimated)
            else:
                api_count = max(1, _count_task_apis(task.id))
                estimated = _api_formula_seconds(task, total_cases, api_count, audio_seconds)
                logger.debug("任务 %s: 基于 API 公式，API数=%s，总预估=%s秒",
                             task.id, api_count, estimated)

        return max(estimated, total_cases * TIME_ESTIMATE_MIN_SECONDS_PER_CASE)

    @staticmethod
    def _resolve_total_cases(task_id) -> int:
        """任务实际用例数：优先 gRPC 进度缓存，其次 gRPC 用例列表。"""
        from shared.utils.task_data_cache import get_task_progress_via_grpc

        grpc_progress = get_task_progress_via_grpc(task_id)
        if grpc_progress and 'actual_total_cases' in grpc_progress:
            return int(grpc_progress.get('actual_total_cases')
                       or grpc_progress.get('total_cases') or 0)
        from shared.clients.grpc_clients import get_task_cases_by_ids
        return _grpc_count(get_task_cases_by_ids, task_id)

    @staticmethod
    def _terminal_time_estimate(task, now):
        """终态任务的时间预估：实际执行时长即预计总时长，不再做画像预估。

        任务结束后时长已定格，重复预估既无意义又要跑历史任务/用例/音频全量查询，
        故直接取实际执行时长（缺失时回落 actual_duration）与结束时刻。
        """
        from shared.utils.event_manager._progress import (
            _compute_elapsed_seconds,
            _to_local_wall_clock,
        )

        elapsed_seconds = _compute_elapsed_seconds(
            getattr(task, 'started_at', None),
            getattr(task, 'completed_at', None),
            getattr(task, 'updated_at', None),
            getattr(task, 'status', None),
        )
        if elapsed_seconds <= 0:
            elapsed_seconds = getattr(task, 'actual_duration', 0) or 0
        return {
            "expected_total_time": int(elapsed_seconds),
            "expected_complete_time": _to_local_wall_clock(
                getattr(task, 'completed_at', None) or getattr(task, 'updated_at', None) or now),
        }
