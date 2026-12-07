# -*- coding: utf-8 -*-
"""
评估维度服务 (WER/SER) API 控制器

该文件定义了评估维度服务的所有 API 端点，包括：
1. 任务创建与处理（本地/远程）
2. 任务状态查询
3. 任务结果获取
4. 任务删除
5. 端点配置管理
6. 并发状态查询
7. 动态并发限制调整
"""

import uuid
import json
import os
import shutil
import threading
import logging
from concurrent.futures import ThreadPoolExecutor
from flask import Blueprint, request, url_for
from werkzeug.utils import secure_filename
from ..models.task import TaskModel
from ..utils.responses import (
    success_response,        # 成功响应工具函数
    error_response,          # 错误响应工具函数
    CODE_VALIDATION_ERROR,   # 参数验证错误码
    CODE_BUSINESS_ERROR,     # 业务逻辑错误码
    CODE_SERVER_ERROR,       # 服务器内部错误码
    CODE_CONCURRENCY_EXCEEDED  # 并发超过限制错误码
)


def _safe_filename(filename):
    """清理文件名，防止路径穿越，同时保留中文等非ASCII字符。

    与 werkzeug.secure_filename 不同，不会将中文替换为下划线。
    仅移除/替换路径穿越危险字符（.., /, \\, 空字符等）。
    """
    import re
    if not filename:
        return ''
    cleaned = filename.replace('\\', '/').replace('\x00', '')
    cleaned = cleaned.split('/')[-1]
    cleaned = re.sub(r'[<>:"|?*]', '_', cleaned)
    cleaned = cleaned.strip('. ')
    return cleaned


from datetime import datetime
from ..config import config  # 配置信息
from ..services.task_service import calculate_in_process, notify_callback  # 线程池计算包装函数 / 事件化回调通知
from ..services.eval_result_publisher import publish_eval_result  # 评估结果事件化发布（Redis）
from ..utils.concurrency import ConcurrencyManager  # 并发管理器

logger = logging.getLogger('api')

# 创建 API Blueprint，所有 API 路由以 /api 开头
api_bp = Blueprint('api', __name__, url_prefix='/api')

class LocalConcurrencyManager:
    """
    本地并发管理器
    
    用于控制本地处理的任务并发数，确保不超过配置的最大并发限制
    """
    _current_concurrency = 0  # 当前并发数
    _lock = threading.Lock()  # 线程锁，确保并发安全
    _max_concurrency = config.LOCAL_MAX_CONCURRENCY  # 最大并发数，从配置中获取

    @classmethod
    def can_start(cls):
        """
        检查是否可以启动新任务
        
        Returns:
            bool: 如果当前并发数小于最大并发数，返回 True，否则返回 False
        """
        with cls._lock:
            return cls._current_concurrency < cls._max_concurrency

    @classmethod
    def try_start(cls):
        """原子地检查并占用一个全局并发位。

        可用（current < max）则 current+1 并返回 True；否则返回 False。
        避免 can_start() + increment() 两步之间的 TOCTOU 竞态。
        """
        with cls._lock:
            if cls._current_concurrency < cls._max_concurrency:
                cls._current_concurrency += 1
                return True
            return False

    @classmethod
    def increment(cls):
        """
        增加当前并发数
        """
        with cls._lock:
            cls._current_concurrency += 1

    @classmethod
    def decrement(cls):
        """
        减少当前并发数
        """
        with cls._lock:
            cls._current_concurrency = max(0, cls._current_concurrency - 1)

    @classmethod
    def get_current(cls):
        """获取当前并发数（线程安全）"""
        with cls._lock:
            return cls._current_concurrency

    @classmethod
    def get_stats(cls):
        """
        获取本地并发统计信息

        Returns:
            dict: 包含最大并发数、当前并发数和可用并发数的字典
        """
        with cls._lock:
            return {
                'max_concurrency': cls._max_concurrency,
                'current_concurrency': cls._current_concurrency,
                'available_concurrency': cls._max_concurrency - cls._current_concurrency
            }

# 文本文件扩展名（读取内容为字符串）
TEXT_FILE_EXTENSIONS = {'.txt', '.stm', '.rttm', '.json', '.csv', '.srt', '.vtt', '.xml', '.tsv'}

# 线程池（任务以 I/O 密集型为主：ASR HTTP 调用、LLM API 调用、文本比较）
# 使用 ThreadPoolExecutor 替代 ProcessPoolExecutor，避免子进程崩溃导致 BrokenProcessPool
_calc_pool = None
_pool_lock = threading.Lock()
_pool_logger = logging.getLogger('api')


def _get_calc_pool():
    """懒加载线程池"""
    global _calc_pool
    with _pool_lock:
        if _calc_pool is None:
            max_workers = config.LOCAL_MAX_CONCURRENCY
            _calc_pool = ThreadPoolExecutor(max_workers=max_workers)
            _pool_logger.info(f"线程池已创建，max_workers={max_workers}")
    return _calc_pool


def _storage_id(task_id=None, case_id=None, fallback=None):
    """生成上传文件存储的相对路径，按 任务id/用例id/评估任务id 组织
    （uploads/<task_id>/<case_id>/<eval_task_id>/）。

    - 同一任务不同用例的录音不再落共享目录；
    - 同一用例的多维度评估各自独立子目录，避免某个维度算完清理时误删
      兄弟维度仍在用的音频；
    - 用例 id / task_id 缺失时逐级回退，非法值回退到随机段。
    """
    def _seg(candidate):
        if candidate in (None, ''):
            return None
        value = str(candidate).strip()
        if not value or value in ('.', '..') or any(sep in value for sep in ('/', '\\')):
            return None
        return secure_filename(value) or None

    task_seg = _seg(task_id)
    case_seg = _seg(case_id)
    eval_seg = _seg(fallback) or f'task_{uuid.uuid4().hex}'

    segs = [seg for seg in (task_seg, case_seg, eval_seg) if seg]
    return os.path.join(*segs)


def cleanup_task_local_files(eval_task_id, caller_task_id=None, caller_test_case_id=None):
    """任务计算完毕后清理本评估任务的本地音频缓存
    （uploads/<task>/<case>/<eval_task_id>/）。

    只删当前 eval_task 独占的子目录，不会误删同一用例其他维度的音频。
    oss:// 音频 / multipart 上传只是处理期临时副本，算完即删，
    避免 eval_static 卷无限增长。task JSON / LLM 审计日志 / 应用日志不在此目录。
    """
    try:
        task_dir = os.path.join(
            config.UPLOAD_DIR,
            _storage_id(caller_task_id, caller_test_case_id, eval_task_id),
        )
        if os.path.isdir(task_dir):
            shutil.rmtree(task_dir, ignore_errors=True)
            logger.info(f"[cleanup] 已清理任务本地音频缓存: {task_dir}")
    except Exception:
        logger.exception(f"[cleanup] 清理任务本地音频缓存失败: eval_task_id={eval_task_id}")


def _upload_binary_to_oss() -> bool:
    """multipart 二进制文件是否上传到对象存储（UPLOAD_STORAGE: local/oss/auto）。

    - local: 保存到 UPLOAD_DIR（默认，行为不变）
    - oss:   上传到对象存储（需配置 OSS_ENDPOINT；RustFS 走多桶 S3 兼容）
    - auto:  OSS 已配置时等同 oss，否则 local
    """
    mode = (config.UPLOAD_STORAGE or 'local').lower()
    if mode == 'local':
        return False
    from ..utils.oss_client import oss_client
    if mode == 'auto':
        return oss_client.enabled
    # oss（显式）：未配置 OSS 时回退本地，避免上传静默失败
    if not oss_client.enabled:
        logger.warning("UPLOAD_STORAGE=oss 但未配置 OSS_ENDPOINT，multipart 上传回退本地存储")
        return False
    return True


def _validate_and_dispatch_task(task_type, task_params, endpoints, caller_task_id=None, caller_test_case_id=None, eval_task_id=None):
    """
    验证任务参数并分发到本地或远程处理。
    被 create_task 和 create_task_upload 共用。
    caller_task_id 为调用方的任务 ID（可选）。
    caller_test_case_id 为调用方的用例 ID（可选）。
    eval_task_id 可由调用方预先生成（如 create_task_upload 需要先存文件）。
    """
    # 支持的任务类型与 calculators 注册表保持一致（app/services/calculators/__init__.py），
    # 动态读取注册表，避免硬编码列表遗漏新注册的 Calculator（如 takeover_latency 等）
    from ..services import calculators  # noqa: F401  导入即完成全部注册
    from ..services.task_service import TaskService
    SUPPORTED_TASK_TYPES = sorted(TaskService.CALCULATORS.keys())
    if task_type not in SUPPORTED_TASK_TYPES:
        return error_response(f"Unsupported task type: {task_type}. Supported types: {SUPPORTED_TASK_TYPES}", code=CODE_BUSINESS_ERROR)

    if task_type in ['wer', 'ser']:
        if 'rounds' not in task_params:
            if not task_params.get('asr_ref') or not task_params.get('asr_hyp'):
                return error_response(f"Missing required fields for {task_type}: asr_ref, asr_hyp", code=CODE_VALIDATION_ERROR)
    elif task_type == 'der':
        # 参考必填；识别结果字段新命名 rttm_hyp/stm_hyp，兼容旧名 rttm_res/stm_res
        required_ref = ['rttm_ref', 'stm_ref']
        missing = [f for f in required_ref if not task_params.get(f)]
        has_hyp = (
            any(task_params.get(f) for f in ('rttm_hyp', 'rttm_res'))
            and any(task_params.get(f) for f in ('stm_hyp', 'stm_res'))
        )
        if missing or not has_hyp:
            missing += ['rttm_hyp', 'stm_hyp']
            return error_response(f"Missing required fields for der: {', '.join(missing)}", code=CODE_VALIDATION_ERROR)
    # xiaoyi_metrics: record_file 可为空，无录音时跳过 ASR 相关指标
    elif task_type == 'interruption_metrics':
        # 走 wav：平台 driver 产 user_wav/ai_wav，由 calculate_interruption_metrics 内部调 asr_server 转 chunks
        # 兼容老调用方直接传已对齐 ASR 结果（user_asr/model_asr 或 *_chunks 别名）
        rounds = task_params.get('rounds') or []
        round_dicts = [rd for rd in rounds if isinstance(rd, dict)] if isinstance(rounds, list) else []
        has_user_input = bool(
            task_params.get('user_wav') or task_params.get('user_asr') or task_params.get('user_chunks')
            or any(rd.get('user_wav') or rd.get('user_asr') or rd.get('user_chunks') for rd in round_dicts)
        )
        has_model_input = bool(
            task_params.get('ai_wav') or task_params.get('model_wav')
            or task_params.get('model_asr') or task_params.get('model_chunks')
            or any(
                rd.get('ai_wav') or rd.get('model_wav')
                or rd.get('model_asr') or rd.get('model_chunks')
                for rd in round_dicts
            )
        )
        if not has_user_input:
            return error_response("Missing required field for interruption_metrics: user_wav (或 user_asr，用户打断 wav/ASR)", code=CODE_VALIDATION_ERROR)
        if not has_model_input:
            return error_response("Missing required field for interruption_metrics: ai_wav (或 model_asr，模型恢复 wav/ASR)", code=CODE_VALIDATION_ERROR)
    elif task_type == 'non_interactive_latency':
        # user_asr / model_asr / user_wav / ai_wav 可能为空（body_template 未包含），
        # 不在此拦截，交给 calculate 层返回带说明的空结果
        pass
    elif task_type == 'noise_latency':
        # model_asr / ai_wav / pcm_first_ms 可能为空（body_template 未包含或驱动未输出），
        # 不在此拦截，交给 calculate 层返回带说明的空结果
        pass
    elif task_type == 'env_judge':
        # 环境理解：需要 ai_wav + user_wav + played_audios + correctAnswer
        _r0_env = (task_params.get('rounds') or [{}])[0] if isinstance(task_params.get('rounds'), list) and task_params.get('rounds') else {}
        _missing = []
        if not (task_params.get('ai_wav') or _r0_env.get('ai_wav')):
            _missing.append('ai_wav')
        if not (task_params.get('user_wav') or _r0_env.get('user_wav')):
            _missing.append('user_wav')
        if not (task_params.get('played_audios') or _r0_env.get('played_audios')):
            _missing.append('played_audios')
        if not (task_params.get('correctAnswer') or _r0_env.get('correctAnswer')):
            _missing.append('correctAnswer')
        if _missing:
            return error_response(f"Missing required field for env_judge: {', '.join(_missing)}", code=CODE_VALIDATION_ERROR)
    elif task_type == 'high_freq_turn_taking':
        # 高频轮换：user_wav + ai_wav 双路音频（从顶层或 rounds[0] 取）
        _rounds_hftt = task_params.get('rounds') or []
        _r0_hftt = _rounds_hftt[0] if (isinstance(_rounds_hftt, list) and _rounds_hftt and isinstance(_rounds_hftt[0], dict)) else {}
        if not (task_params.get('user_wav') or _r0_hftt.get('user_wav')):
            return error_response("Missing required field for high_freq_turn_taking: user_wav (用户通道音频)", code=CODE_VALIDATION_ERROR)
        if not (task_params.get('ai_wav') or _r0_hftt.get('ai_wav')):
            return error_response("Missing required field for high_freq_turn_taking: ai_wav (AI回复通道音频)", code=CODE_VALIDATION_ERROR)
    elif task_type == 'high_freq_llm_judge':
        # 高频LLM裁判：模型回复音频(ai_wav) 或 录屏(record_file/video_path/record_path) + rounds 多轮文本
        _r0_hflj = (task_params.get('rounds') or [{}])[0] if isinstance(task_params.get('rounds'), list) and task_params.get('rounds') else {}
        has_audio = (
            task_params.get('ai_wav') or _r0_hflj.get('ai_wav')
            or task_params.get('record_file') or task_params.get('video_path') or task_params.get('record_path')
        )
        if not has_audio:
            return error_response("Missing required field for high_freq_llm_judge: ai_wav (模型回复音频) 或 record_file/video_path (录屏/音频)，至少需要一个", code=CODE_VALIDATION_ERROR)
        if not task_params.get('rounds'):
            return error_response("Missing required field for high_freq_llm_judge: rounds (多轮文本数据)", code=CODE_VALIDATION_ERROR)

    if eval_task_id is None:
        eval_task_id = f"task_{uuid.uuid4().hex}"

    if endpoints:
        from ..services.remote_service import remote_service
        try:
            remote_task_id = remote_service.create_remote_task(
                task_type=task_type,
                task_params=task_params,
                endpoints=endpoints,
                caller_task_id=caller_task_id,
                caller_test_case_id=caller_test_case_id
            )
            # 远程转发已完成（文件已读入内存 multipart 上传），本地副本不再需要
            cleanup_task_local_files(eval_task_id, caller_task_id, caller_test_case_id)
            base_url = request.host_url.rstrip('/')
            return success_response({
                "eval_task_id": remote_task_id,
                "task_id": caller_task_id,
                "status_url": f"{base_url}/api/get_status/{remote_task_id}",
                "final_result_url": f"{base_url}/api/get_final_result/{remote_task_id}",
                "task_type": task_type,
                "msg": "任务已分发到远程端点处理"
            })
        except RuntimeError as e:
            return error_response(str(e), code=CODE_CONCURRENCY_EXCEEDED)
    else:
        # 本地处理：解析 oss:// 路径为本地文件（双模式支持，与 multipart 上传并存）。
        # 未配置 OSS 时原样返回，不影响既有传参方式。排队任务同样需要真实文件路径。
        from ..utils.oss_client import resolve_oss_paths
        task_params = resolve_oss_paths(
            task_params,
            local_dir=os.path.join(config.UPLOAD_DIR, _storage_id(caller_task_id, caller_test_case_id, eval_task_id)),
        )

        # 并发控制：全局并发位（LocalConcurrencyManager）与维度并发位（ConcurrencyManager）
        # 双重限制。任一已满 → 不再 400 拒绝，创建为 pending 任务，由后台文件 worker
        # （TaskService._process_tasks）按相同限制排队执行；计算完成后 _run_task 通过
        # notify_callback 主动通知主服务。
        # （主服务侧已支持：回调写结果 + 兜底结算补查，pending 不会导致用例误判失败）
        got_global = LocalConcurrencyManager.try_start()
        got_dim = False
        if got_global:
            got_dim = ConcurrencyManager.try_start(task_type)
            if not got_dim:
                # 全局并发位已占用但该维度并发已满 → 释放全局位，任务走排队
                LocalConcurrencyManager.decrement()

        if not got_global or not got_dim:
            reason = f"全局并发({config.LOCAL_MAX_CONCURRENCY})" if not got_global \
                else f"维度并发({task_type})"
            TaskModel.create_task(
                eval_task_id=eval_task_id,
                task_type=task_type,
                task_params=task_params,
                endpoints=None,
                endpoint_url=None,
                task_id=caller_task_id,
                test_case_id=caller_test_case_id
            )
            logger.info(
                f"[queue] 评估{reason}已满，任务进入排队: "
                f"eval_task_id={eval_task_id}, task_type={task_type}, caller_task_id={caller_task_id}, caller_test_case_id={caller_test_case_id}"
            )
            base_url = request.host_url.rstrip('/')
            return success_response({
                "eval_task_id": eval_task_id,
                "task_id": caller_task_id,
                "status_url": f"{base_url}/api/get_status/{eval_task_id}",
                "final_result_url": f"{base_url}/api/get_final_result/{eval_task_id}",
                "task_type": task_type,
                "queued": True,
                "msg": f"评估{reason}已满，任务已进入排队等待"
            })

        try:
            TaskModel.create_task(
                eval_task_id=eval_task_id,
                task_type=task_type,
                task_params=task_params,
                endpoints=None,
                endpoint_url=None,
                task_id=caller_task_id,
                test_case_id=caller_test_case_id
            )
            TaskModel.update_task_status(eval_task_id, 'processing', started_at=datetime.now().isoformat())
        except Exception:
            LocalConcurrencyManager.decrement()
            ConcurrencyManager.decrement(task_type)
            raise

        def process_local_task(eval_task_id, task_type, task_params,
                               caller_task_id=None, caller_test_case_id=None):
            # 事件化回调：调用方传 callback_url，算完后主动通知，替代调用方轮询等待
            callback_url = task_params.get('callback_url') if isinstance(task_params, dict) else None
            # caller_task_id 由入参显式传入（task_id 在 create_task 分发前已从
            # task_params 剥离，任务记录里的 task_id 才是调用方任务 ID 的正确来源）

            try:
                pool = _get_calc_pool()
                future = pool.submit(calculate_in_process, task_type, task_params)
                result = future.result()  # 阻塞等待线程完成，但释放 GIL，不阻塞 HTTP 处理线程

                # 任务已被调用方取消（cancel_task）：不写结果、不回调，避免旧任务覆盖新结果
                if TaskModel.is_canceled(eval_task_id):
                    logger.info(
                        f"[process_local_task] 任务已被取消，跳过写结果与回调: "
                        f"eval_task_id={eval_task_id}, task_type={task_type}"
                    )
                    return

                if task_type in ('xiaoyi_metrics', 'takeover_latency') and isinstance(result, dict):
                    tl = result.get('takeover_latency')
                    if tl:
                        logger.info(
                            f"[takeover_latency] takeover_latency_ms={tl.get('takeover_latency_ms')} "
                            f"user_last_word_end_ms={tl.get('user_last_word_end_ms')} "
                            f"ai_first_word_start_ms={tl.get('ai_first_word_start_ms')} "
                            f"message={tl.get('message')}"
                        )
                # calculator 返回 is_success=False 表示评估内部失败（如 LLM 调用失败），
                # 任务应标记为 failed，而非 completed
                if isinstance(result, dict) and result.get('is_success') is False:
                    error_msg = result.get('message', '评估失败')
                    logger.error(f"[process_local_task] 评估内部失败 eval_task_id={eval_task_id}: {error_msg}")
                    TaskModel.update_task_status(
                        eval_task_id,
                        'failed',
                        completed_at=datetime.now().isoformat(),
                        error_msg=error_msg
                    )
                    notify_callback(callback_url, eval_task_id, task_type, caller_task_id,
                                    'failed', error_msg=error_msg)
                    publish_eval_result(eval_task_id, task_type, caller_task_id,
                                        'failed', error_msg=error_msg)
                    return
                TaskModel.update_task_status(
                    eval_task_id,
                    'completed',
                    completed_at=datetime.now().isoformat(),
                    result=result
                )
                notify_callback(callback_url, eval_task_id, task_type, caller_task_id,
                                'completed', result=result)
                publish_eval_result(eval_task_id, task_type, caller_task_id,
                                    'completed', result=result)
            except Exception as e:
                logger.exception(f"[process_local_task] 任务失败 eval_task_id={eval_task_id} task_type={task_type}: {e}")
                TaskModel.update_task_status(
                    eval_task_id,
                    'failed',
                    completed_at=datetime.now().isoformat(),
                    error_msg=str(e)
                )
                notify_callback(callback_url, eval_task_id, task_type, caller_task_id,
                                'failed', error_msg=str(e))
                publish_eval_result(eval_task_id, task_type, caller_task_id,
                                    'failed', error_msg=str(e))
            finally:
                # 算完即删：清理本任务下载/上传的音频缓存，防止 eval_static 卷膨胀
                cleanup_task_local_files(eval_task_id, caller_task_id, caller_test_case_id)

        def _run_with_decrement(*args, **kwargs):
            try:
                process_local_task(*args, **kwargs)
            finally:
                LocalConcurrencyManager.decrement()
                ConcurrencyManager.decrement(task_type)

        thread = threading.Thread(target=_run_with_decrement,
                                  args=(eval_task_id, task_type, task_params,
                                        caller_task_id, caller_test_case_id))
        thread.daemon = True
        thread.start()

        base_url = request.host_url.rstrip('/')
        return success_response({
            "eval_task_id": eval_task_id,
            "task_id": caller_task_id,
            "status_url": f"{base_url}/api/get_status/{eval_task_id}",
            "final_result_url": f"{base_url}/api/get_final_result/{eval_task_id}",
            "task_type": task_type,
            "msg": "任务已创建，正在本地处理"
        })


@api_bp.route('/create_task', methods=['POST'])
def create_task():
    """
    创建评估任务
    
    支持本地处理和远程分发两种模式：
    1. 无 endpoints 参数：任务在本地处理
    2. 有 endpoints 参数：任务分发到远程端点处理
    
    请求参数（通用）：
        task_type (str, optional): 任务类型，可选值：'wer', 'ser', 'der', 'cpwer', 'tcpwer', 'stm_wer'，默认值：'wer'
        source_lang (str, optional): 源语言
        target_lang (str, optional): 目标语言
        translate_direct (str, optional): 翻译方向
        endpoints (list, optional): 远程端点列表，用于分布式任务调度
    
    WER/SER 专用参数（纯文本）：
        asr_ref (str): 参考文本（标准答案）
        asr_hyp (str): ASR 识别结果（待评估文本）
    
    CPWER/TCPWER/STM_WER 专用参数（STM格式）：
        stm_ref (str): 参考文本的 STM 格式
        stm_hyp (str): 识别结果的 STM 格式
        collar (float, optional): tcpwer 的时间约束参数（秒），默认 0.0
    
    DER 专用参数：
        rttm_ref (str): 参考音频的 RTTM 文件路径或内容
        stm_ref (str): 参考音频的 STM 文件路径或内容
        rttm_hyp (str): 识别结果的 RTTM 文件路径或内容（兼容旧名 rttm_res）
        stm_hyp (str): 识别结果的 STM 文件路径或内容（兼容旧名 stm_res）
    
    其他参数将作为 task_params 传递给具体计算逻辑进行校验
    
    Returns:
        json: 包含任务 ID、状态查询 URL 和结果查询 URL 的响应
    """
    if not request.is_json:
        return error_response("Content-Type must be application/json", status_code=415, code=CODE_VALIDATION_ERROR)
    
    data = request.get_json()
    task_type = data.get('task_type', 'wer')
    endpoints = data.get('endpoints')
    caller_task_id = data.pop('task_id', None)
    caller_test_case_id = data.pop('test_case_id', None)
    task_params = {k: v for k, v in data.items() if k not in ['task_type', 'endpoints', 'task_id', 'test_case_id']}

    return _validate_and_dispatch_task(task_type, task_params, endpoints, caller_task_id=caller_task_id, caller_test_case_id=caller_test_case_id)


@api_bp.route('/create_task_upload', methods=['POST'])
def create_task_upload():
    """
    创建评估任务（支持文件上传）

    接收 multipart/form-data 请求：
    - 表单字段：task_type, endpoints (JSON字符串), 其他标量参数
    - 文件字段：通过 request.files 接收
      - 文本文件 (.txt/.stm/.rttm/.json/.csv/.srt/.vtt): 读取内容为字符串
      - 二进制文件 (.wav/.mp3 等): 保存到上传目录，使用文件路径
    """
    task_type = request.form.get('task_type', 'wer')
    caller_task_id = request.form.get('task_id')
    caller_test_case_id = request.form.get('test_case_id')
    eval_task_id = f"task_{uuid.uuid4().hex}"
    storage_id = _storage_id(caller_task_id, caller_test_case_id, eval_task_id)
    upload_dir = os.path.join(config.UPLOAD_DIR, storage_id)
    os.makedirs(upload_dir, exist_ok=True)
    # 现在 storage_id 始终按 uploads/<task_id>/<case_id>/<eval_task_id> 分层，
    # 每个评估任务独占子目录；仅当逐级都无效、只剩随机段时才视为共享目录并加前缀。
    shared_storage = os.sep not in storage_id

    # 解析 endpoints（JSON 字符串）
    endpoints = None
    endpoints_str = request.form.get('endpoints')
    if endpoints_str:
        try:
            endpoints = json.loads(endpoints_str)
        except json.JSONDecodeError:
            return error_response("Invalid endpoints JSON format", code=CODE_VALIDATION_ERROR)

    # 构建 task_params：从 form 字段中提取（排除 task_type、endpoints、task_id 和 test_case_id）
    task_params = {}
    for key in request.form:
        if key not in ('task_type', 'endpoints', 'task_id', 'test_case_id'):
            task_params[key] = request.form[key]

    # 处理文件字段
    uploaded_file_paths = {}  # field_name → 保存后的本地路径
    for field_name, file_storage in request.files.items():
        if not file_storage or not file_storage.filename:
            continue

        filename = _safe_filename(file_storage.filename)
        if not filename:
            filename = f"upload_{uuid.uuid4().hex}"

        ext = os.path.splitext(filename)[1].lower()

        if ext in TEXT_FILE_EXTENSIONS:
            # 文本文件：读取内容为字符串
            content = file_storage.read().decode('utf-8', errors='replace')
            task_params[field_name] = content
        else:
            # 二进制文件：按存储后端配置落位（本地路径 或 oss:// 引用）
            # 共享目录下加 12 位随机前缀防同名覆盖（设备音频槽位号每批次从头计数，
            # 不同用例会产出完全同名的录音，如 r1_100016_..._client_in.wav）
            if shared_storage:
                filename = f"{uuid.uuid4().hex[:12]}_{filename}"
            if _upload_binary_to_oss():
                # 流式上传到对象存储：audios/{storage_id}/{filename}，task_params 记 oss:// 引用，
                # 本地不落盘、不整文件进内存（upload_fileobj 分块传输）；
                # 计算时按 OSS_RESOLVE_MODE 读取（stream 直读 / download 下载）
                from ..utils.oss_client import oss_client
                oss_key = f"{config.AUDIO_OSS_CATEGORY}/{storage_id.replace(os.sep, '/')}/{filename}"
                oss_ref = oss_client.upload_stream(file_storage.stream, oss_key)
                task_params[field_name] = oss_ref
                uploaded_file_paths[field_name] = oss_ref
            else:
                file_path = os.path.join(upload_dir, filename)
                file_storage.save(file_path)
                task_params[field_name] = file_path
                uploaded_file_paths[field_name] = file_path

    # 解析 rounds 及顶层结构化字段 JSON 字符串，并把 __MULTIPART__ 占位符替换为上传后的实际路径
    # 占位符可能出现在任意嵌套层级（如被播放音频 rounds[i].audios[j].audio_path，
    # 对应深路径 key 'rounds_0_played_audios_0_audio_path'），需递归遍历 dict/list 还原
    def _restore_multipart_placeholders(value):
        """递归还原嵌套结构中的 __MULTIPART__ 占位符为上传落盘路径"""
        if isinstance(value, dict):
            return {k: _restore_multipart_placeholders(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_restore_multipart_placeholders(item) for item in value]
        if isinstance(value, str) and value.startswith('__MULTIPART__:'):
            placeholder_key = value.split(':', 1)[1]
            # 未命中时保持占位符原值（与旧逻辑一致，便于排查缺失文件）
            return uploaded_file_paths.get(placeholder_key, value)
        return value

    rounds_str = task_params.get('rounds')
    if rounds_str and isinstance(rounds_str, str):
        try:
            rounds_list = json.loads(rounds_str)
            if isinstance(rounds_list, list):
                task_params['rounds'] = _restore_multipart_placeholders(rounds_list)
        except (json.JSONDecodeError, TypeError):
            pass  # rounds 不是合法 JSON，保持原样

    # 顶层结构化字段（如 played_audios）：JSON 字符串内部也可能携带 __MULTIPART__ 占位符
    for fld, val in list(task_params.items()):
        if fld == 'rounds' or not isinstance(val, str) or '__MULTIPART__:' not in val:
            continue
        try:
            parsed = json.loads(val)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, (dict, list)):
            task_params[fld] = json.dumps(
                _restore_multipart_placeholders(parsed), ensure_ascii=False
            )

    # xiaoyi_metrics / turn_taking / takeover_latency / interruption_metrics：把 rounds 里的字段提到顶层，供校验和计算使用
    # （record_file / user_wav / ai_wav 已作为文件上传保存，这里补充其他标量字段；
    #   interruption_metrics 走 wav 路径，user_wav/ai_wav 同样需提顶层供 calculate_interruption_metrics 取值）
    # 单轮取 rounds[0]；多轮取最后一轮 rounds[-1]
    if task_type in ('xiaoyi_metrics', 'turn_taking', 'takeover_latency', 'interruption_metrics', 'env_judge'):
        rounds_list = task_params.get('rounds')
        if isinstance(rounds_list, list) and len(rounds_list) >= 1 and isinstance(rounds_list[-1], dict):
            rd = rounds_list[-1]
            for fld in ('record_file', 'user_wav', 'ai_wav', 'played_audios', 'pause', 'first_frame_ms', 'start_ms', 'input', 'input_lastword', 'offset_ms', 'correctAnswer', 'env_type'):
                val = rd.get(fld)
                if val is not None and val != '' and not task_params.get(fld):
                    task_params[fld] = val

    return _validate_and_dispatch_task(task_type, task_params, endpoints, caller_task_id=caller_task_id, caller_test_case_id=caller_test_case_id, eval_task_id=eval_task_id)

@api_bp.route('/status', methods=['GET'])
def get_status_info():
    """
    获取并发状态信息
    
    返回本地并发状态和各远程端点的并发情况
    
    Returns:
        json: 包含本地并发统计和远程端点并发统计的响应
    """
    local_stats = LocalConcurrencyManager.get_stats()
    dimension_stats = ConcurrencyManager.get_stats()
    from ..services.remote_service import remote_service
    remote_stats = remote_service.get_endpoints_stats()
    
    endpoints = TaskModel.get_all_endpoints()
    worker_concurrency = {}
    for ep in endpoints:
        url = ep['url']
        ep_stats = remote_stats.get(url, {})
        current = sum(ep_stats.values()) if ep_stats else 0
        
        capabilities = ep.get('capabilities', {})
        max_by_cap = {}
        for task_type, cap in capabilities.items():
            if isinstance(cap, dict):
                max_by_cap[task_type] = cap.get('max_process', 1)
            else:
                max_by_cap[task_type] = 1
        
        worker_concurrency[url] = {
            'current': current,
            'max': ep.get('max_process', 1),
            'available': max(0, ep.get('max_process', 1) - current),
            'by_task_type': max_by_cap
        }
    
    return success_response({
        "local": local_stats,
        "dimension": dimension_stats,
        "worker_concurrency": worker_concurrency
    })

@api_bp.route('/get_status/<eval_task_id>', methods=['GET'])
def get_status(eval_task_id):
    """
    获取指定任务的状态
    
    Args:
        eval_task_id (str): 评估任务 ID
    
    Returns:
        json: 包含任务状态、类型、时间等信息的响应
    """
    task = TaskModel.get_task(eval_task_id)
    if not task:
        return error_response("Task not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    return success_response({
        "eval_task_id": task['eval_task_id'],
        "task_id": task.get('task_id'),
        "test_case_id": task.get('test_case_id'),
        "status": task['status'],
        "task_type": task['task_type'],
        "created_at": task['created_at'],
        "started_at": task['started_at'],
        "completed_at": task['completed_at'],
        "error_msg": task['error_msg']
    })

@api_bp.route('/get_final_result/<eval_task_id>', methods=['GET'])
def get_final_result(eval_task_id):
    """
    获取指定任务的最终评估结果
    
    Args:
        eval_task_id (str): 评估任务 ID
    
    Returns:
        json: 包含评估结果的响应
    """
    task = TaskModel.get_task(eval_task_id)
    if not task:
        return error_response("Task not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    if task['status'] == 'pending' or task['status'] == 'processing':
        return error_response("Task is still processing", status_code=202, code=CODE_BUSINESS_ERROR, data={
            "eval_task_id": eval_task_id,
            "status": task['status']
        })
    
    if task['status'] == 'failed':
        return error_response(f"Task failed: {task['error_msg']}", status_code=500, code=CODE_SERVER_ERROR, data={
            "eval_task_id": eval_task_id,
            "status": "failed",
            "error_msg": task['error_msg']
        })
    
    result = task['result'] if task['result'] else {}
    if isinstance(result, str):
        result = json.loads(result)
    
    return success_response({
        "eval_task_id": task['eval_task_id'],
        "task_id": task.get('task_id'),
        "test_case_id": task.get('test_case_id'),
        "status": task['status'],
        "result": result,
        "task_type": task['task_type'],
        "completed_at": task['completed_at']
    })

@api_bp.route('/delete_task/<eval_task_id>', methods=['DELETE'])
def delete_task(eval_task_id):
    """
    删除指定任务
    
    Args:
        eval_task_id (str): 评估任务 ID
    
    Returns:
        json: 删除结果响应
    """
    if TaskModel.delete_task(eval_task_id):
        return success_response({"eval_task_id": eval_task_id}, msg=f"任务 {eval_task_id} 已成功删除")
    else:
        return error_response("Task not found", status_code=404, code=CODE_BUSINESS_ERROR)

@api_bp.route('/cancel_task/<eval_task_id>', methods=['DELETE'])
def cancel_task(eval_task_id):
    """取消指定任务（标记为 canceled，不删除文件）。

    取消语义：
    - 排队中（pending）的任务：后台 worker 不再启动；
    - 正在计算（processing）的任务：计算完成后由计算线程检查取消标志，
      跳过写结果与回调（见 process_local_task / TaskService._run_task），
      调用方不会再收到该任务的完成回调。
    幂等：任务已取消或已存在即返回成功。
    """
    if TaskModel.cancel_task(eval_task_id):
        return success_response({"eval_task_id": eval_task_id}, msg=f"任务 {eval_task_id} 已成功取消")
    else:
        return error_response("Task not found", status_code=404, code=CODE_BUSINESS_ERROR)

@api_bp.route('/endpoints', methods=['GET'])
def list_endpoints():
    """
    列出所有已配置的远程端点
    
    Returns:
        json: 包含所有端点配置的响应
    """
    endpoints = TaskModel.get_all_endpoints()
    return success_response({"endpoints": endpoints})

@api_bp.route('/endpoints', methods=['POST'])
def create_endpoint():
    """
    创建新的远程端点配置
    
    请求参数：
        url (str): 远程服务的基础 URL
        name (str, optional): 端点名称
        capabilities (dict, optional): 详细的并发能力配置
        task_types (list, optional): 支持的任务类型列表
        max_process (int, optional): 默认最大并发数，默认值：1
    
    Returns:
        json: 包含创建的端点配置的响应
    """
    if not request.is_json:
        return error_response("Content-Type must be application/json", status_code=415, code=CODE_VALIDATION_ERROR)
    
    data = request.get_json()
    url = data.get('url')
    name = data.get('name')
    capabilities = data.get('capabilities')
    task_types = data.get('task_types')
    max_process = data.get('max_process', 1)
    
    if not url:
        return error_response("Missing required field: url", code=CODE_VALIDATION_ERROR)
    
    TaskModel.create_endpoint(url, name, capabilities, task_types, max_process)
    
    endpoint = TaskModel.get_endpoint(url)
    return success_response({"endpoint": endpoint}, msg=f"端点 {url} 已成功创建")

@api_bp.route('/endpoints/<path:url>', methods=['GET'])
def get_endpoint(url):
    """
    获取指定端点的配置信息
    
    Args:
        url (str): 端点 URL
    
    Returns:
        json: 包含端点配置的响应
    """
    endpoint = TaskModel.get_endpoint(url)
    if not endpoint:
        return error_response("Endpoint not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    return success_response({"endpoint": endpoint})

@api_bp.route('/endpoints/<path:url>', methods=['PUT'])
def update_endpoint(url):
    """
    更新指定端点的配置信息
    
    Args:
        url (str): 端点 URL
    
    请求参数（均为可选）：
        name (str): 端点名称
        capabilities (dict): 详细的并发能力配置
        task_types (list): 支持的任务类型列表
        max_process (int): 默认最大并发数
    
    Returns:
        json: 包含更新后的端点配置的响应
    """
    if not request.is_json:
        return error_response("Content-Type must be application/json", status_code=415, code=CODE_VALIDATION_ERROR)
    
    data = request.get_json()
    name = data.get('name')
    capabilities = data.get('capabilities')
    task_types = data.get('task_types')
    max_process = data.get('max_process')
    
    if not TaskModel.get_endpoint(url):
        return error_response("Endpoint not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    TaskModel.update_endpoint(url, name, capabilities, task_types, max_process)
    
    endpoint = TaskModel.get_endpoint(url)
    return success_response({"endpoint": endpoint}, msg=f"端点 {url} 已成功更新")

@api_bp.route('/endpoints/<path:url>', methods=['DELETE'])
def delete_endpoint(url):
    """
    删除指定的端点配置
    
    Args:
        url (str): 端点 URL
    
    Returns:
        json: 删除结果响应
    """
    if not TaskModel.delete_endpoint(url):
        return error_response("Endpoint not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    return success_response({"url": url}, msg=f"端点 {url} 已成功删除")

@api_bp.route('/endpoints/<path:url>/concurrency/<task_type>', methods=['PUT'])
def update_endpoint_concurrency(url, task_type):
    """
    动态更新指定端点对特定任务类型的并发限制
    
    Args:
        url (str): 端点 URL
        task_type (str): 任务类型，可选值：'wer', 'ser'
    
    请求参数：
        max_process (int): 新的最大并发数，必须 >= 0
    
    Returns:
        json: 包含更新后的端点配置和更新信息的响应
    """
    # 与 calculators 注册表保持一致（app/services/calculators/__init__.py），动态读取避免硬编码脱节
    from ..services import calculators  # noqa: F401  导入即完成全部注册
    from ..services.task_service import TaskService
    if task_type not in TaskService.CALCULATORS:
        return error_response(f"Unsupported task type: {task_type}", code=CODE_BUSINESS_ERROR)
    
    if not request.is_json:
        return error_response("Content-Type must be application/json", status_code=415, code=CODE_VALIDATION_ERROR)
    
    data = request.get_json()
    max_process = data.get('max_process')
    
    if max_process is None or max_process < 0:
        return error_response("Invalid max_process value", code=CODE_VALIDATION_ERROR)
    
    if not TaskModel.get_endpoint(url):
        return error_response("Endpoint not found", status_code=404, code=CODE_BUSINESS_ERROR)
    
    TaskModel.update_endpoint_concurrency(url, task_type, max_process)

    endpoint = TaskModel.get_endpoint(url)
    return success_response({
        "endpoint": endpoint,
        "updated": {
            "task_type": task_type,
            "max_process": max_process
        }
    }, msg=f"端点 {url} 的 {task_type} 任务并发限制已更新为 {max_process}")
