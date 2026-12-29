"""API 单轮任务执行：端点设置、健康检查、创建任务、等待完成、获取结果、删除任务"""
import time
import os
import json
import logging
import random

_logger = logging.getLogger(__name__)

from api_test_service.infrastructure.adapters import vendor_adapter_registry
from shared.utils.dto_utils import dto_to_dict
from shared.utils.api_output_extractor import (
    META_FALLBACK_KEYS,
    SOURCE_DECLARED,
    SOURCE_META_FALLBACK,
    build_eval_output,
    extract_api_output_fields,
    get_api_output_field_defs,
    get_output_transform_types,
)
from shared.utils.audio_path_utils import resolve_audio_local_path
from api_test_service.domain.services.eval_output_transform_service import (
    EvalOutputTransformService,
)
from api_test_service.infrastructure.acl import AlgorithmQueryAclRepositoryImpl
from shared.utils.config_manager import config_manager

# 跨服务出站 gRPC 经 ACL 仓储（返回 DTO），不返回 raw dict
_algo_acl = AlgorithmQueryAclRepositoryImpl()


class APITaskRunner:
    """API 单轮任务执行器"""

    def __init__(self, executor):
        self._executor = executor

    @property
    def _log(self):
        return self._executor._log

    def setup_endpoints(self, task_id, tc_rel_id, case_name, api_config):
        """设置 API 端点和负载均衡"""
        import os
        api_paths = {
            'health': os.environ.get('API_PATH_HEALTH', '/health'),
            'status': os.environ.get('API_PATH_STATUS', '/api/status'),
            'create_task': os.environ.get('API_PATH_CREATE_TASK', '/api/create_task'),
            'get_status': os.environ.get('API_PATH_GET_STATUS', '/api/get_status/{task_id}'),
            'get_frame_results': os.environ.get('API_PATH_GET_FRAME_RESULTS', '/api/get_frame_results/{task_id}'),
            'get_final_result': os.environ.get('API_PATH_GET_FINAL_RESULT', '/api/get_final_result/{task_id}'),
            'delete_task': os.environ.get('API_PATH_DELETE_TASK', '/api/delete_task/{task_id}')
        }

        base_urls = []
        endpoints = api_config.api_endpoints if hasattr(api_config, 'api_endpoints') and api_config.api_endpoints else []
        main_url = api_config.endpoint if hasattr(api_config, 'endpoint') and api_config.endpoint else ''

        if main_url:
            base_urls = [main_url.rstrip('/')]
        elif endpoints:
            base_urls = [ep.get('endpoint', '').rstrip('/') for ep in endpoints if ep.get('endpoint')]
        else:
            base_urls = ['']

        engine = self._executor.execution_engine
        with engine.api_entry_lock:
            for url in base_urls:
                if url not in engine.api_entry_status:
                    engine.api_entry_status[url] = {'available': True, 'fail_count': 0}

        def select_base_url():
            with engine.api_entry_lock:
                available_urls = [url for url in base_urls
                                  if engine.api_entry_status.get(url, {}).get('available', True)]
                if not available_urls:
                    available_urls = base_urls
                return random.choice(available_urls) if available_urls else None

        def release_base_url(url):
            pass

        return api_paths, select_base_url, release_base_url

    def health_check(self, task_id, case_name, audio, api_config, api_specific_config, api_paths, select_base_url, release_base_url, algorithm_type=None):
        """执行健康检查"""
        self._executor._handle_control(task_id)
        context = {
            "case_name": case_name,
            "audio_id": audio.get('id') if audio else None,
            "asr_ref": audio.get('asr_text', '') if audio else "",
            "timestamp": int(time.time())
        }

        audio_file_path = audio.get('file_path', '') if audio else ''
        # 存储引用（oss:// 等）与历史绝对路径统一解析为本地可用路径，
        # 不做 normpath（会破坏 scheme 前缀，INT-106）
        audio_local_path = resolve_audio_local_path(audio_file_path) if audio_file_path else ''

        if not audio or not audio_local_path:
            error_msg = f"音频文件不存在或无法从存储解析: {audio_file_path or '(空)'}"
            self._log('ERROR', error_msg, task_id, api_config=api_config)
            raise Exception(error_msg)

        health_url = None
        main_url = api_config.endpoint if hasattr(api_config, 'endpoint') and api_config.endpoint else ''
        selected_url_for_health = None

        if main_url and main_url.startswith('http'):
            health_url = f"{main_url.rstrip('/')}{api_paths['health']}"
        else:
            selected_url_for_health = select_base_url()
            if selected_url_for_health and selected_url_for_health.startswith('http'):
                health_url = f"{selected_url_for_health.rstrip('/')}{api_paths['health']}"
            else:
                health_url = api_paths['health']

        self._log('INFO', f"执行健康检查: {health_url}", task_id, api_config=api_config)

        try:
            health_driver = vendor_adapter_registry.create_from_config(
                api_config, api_specific_config, algorithm_type=algorithm_type,
                endpoint=health_url)
            health_result = health_driver.execute({}, method='GET')
            if not health_result['success']:
                status_code = health_result.get('status_code', 0)
                if status_code in [404, 405]:
                    self._log('WARNING', f"健康检查路径不存在({status_code})，跳过: {health_url}", task_id, api_config=api_config)
                else:
                    error_msg = f"健康检查失败: {health_result['error']}"
                    self._log('ERROR', error_msg, task_id, api_config=api_config)
                    raise Exception(error_msg)
            else:
                health_data = health_result.get('json', {})
                health_status = health_data.get('status', '')
                if health_status and health_status not in ('healthy', 'success'):
                    raise Exception(f"健康检查失败: 服务状态异常 - {health_status}")
                self._log('INFO', f"健康检查成功，服务状态: {health_status or 'ok'}", task_id, api_config=api_config)
        finally:
            if selected_url_for_health:
                release_base_url(selected_url_for_health)

        return context

    @staticmethod
    def _load_input_mappings(algorithm_type, api_id) -> dict:
        """用例参数 → API 输入字段映射（target_param → 映射行）。

        `param_mappings` 里 `source='case'` + `source_direction='input'` 的行，
        表示「用例参数 source_param 供给 API 输入字段 target_param」。读侧失败
        （算法服务不可用 / 旧数据）按「无映射」处理，不阻断执行，保持同名兜底。
        """
        try:
            rows = _algo_acl.get_param_mapping(algorithm_type, 'case', api_id=api_id)
        except Exception as exc:  # noqa: BLE001
            _logger.debug("读取输入映射失败，按同名兜底: %s", exc)
            return {}
        mappings = {}
        for row in rows or []:
            item = dto_to_dict(row)
            if not item or item.get('source_direction') != 'input':
                continue
            target = item.get('target_param')
            if target:
                mappings[target] = item
        return mappings

    def create_task(self, task_id, audio, api_config, api_specific_config, api_paths, select_base_url, release_base_url, algorithm_type='translation'):
        """创建 API 任务"""
        self._executor._handle_control(task_id)
        selected_url = select_base_url()
        create_task_url = f"{selected_url}{api_paths['create_task']}"
        self._log('INFO', f"创建任务: {create_task_url}", task_id, api_config=api_config)

        try:
            create_task_driver = vendor_adapter_registry.create_from_config(
                api_config, api_specific_config, algorithm_type=algorithm_type,
                endpoint=create_task_url)

            audio_path = audio.get('file_path')
            # 存储引用原样透传（DUT 侧经统一存储层解析，见
            # api_test_service/infrastructure/adapters/common/audio_input.py），不做 normpath

            vendor = api_specific_config.get('vendor')
            if not vendor and hasattr(api_config, 'vendor') and api_config.vendor:
                vendor = api_config.vendor
            if not vendor and hasattr(api_config, 'meta') and isinstance(api_config.meta, dict):
                vendor = api_config.meta.get('vendor')
            if not vendor:
                vendor = "volc_ast"

            endpoints = []
            if hasattr(api_config, 'api_endpoints') and api_config.api_endpoints:
                endpoints = [ep for ep in api_config.api_endpoints if ep.get('endpoint')]

            # 并发参数配置化：api_config 未配置时回退到 config_manager 默认值
            max_process = getattr(api_config, 'default_max_process', None) or config_manager.get_value('api_executor', 'default_max_process', 5)
            max_timeout = getattr(api_config, 'max_timeout', 30) or 30

            # INT-1757（C6b）：API 入参声明按本 API 实例作用域取（api_config.id）
            field_mappings = dto_to_dict(_algo_acl.get_field_mappings(
                algorithm_type, api_id=getattr(api_config, 'id', None))) or {}
            api_input_fields = (field_mappings.get('original', {}) or {}).get('api', {}).get('input', {})
            case_config = api_specific_config.get('case_config', {})

            # 内联实现 build_create_task_data 逻辑
            import base64 as _b64
            case_params = case_config.get('algorithm_params', {}) if case_config else {}
            param_sources = {**case_params}
            explicit_params = {
                'audio_path': audio_path,
                'audio_url': audio_path,
                'vendor': vendor,
                'max_process': max_process,
                'max_timeout': max_timeout,
                'endpoints': endpoints
            }
            for k, v in explicit_params.items():
                if v is not None:
                    param_sources[k] = v

            _transforms = {
                'none': lambda x: x,
                'json_parse': lambda x: json.loads(x) if isinstance(x, str) else x,
                'base64': lambda x: _b64.b64encode(x.encode()).decode() if isinstance(x, str) else x,
                'to_string': lambda x: str(x) if x is not None else '',
                'to_int': lambda x: int(x) if x is not None else 0,
                'to_float': lambda x: float(x) if x is not None else 0.0,
                'to_bool': lambda x: bool(x) if x is not None else False,
            }

            # 用例参数 → API 输入字段的映射（param_mappings: source='case',
            # source_direction='input', source_param=用例参数 code,
            # target_param=API 输入字段 code）。没有映射行时按同名字段兜底，
            # 存量用例行为不变；有映射时以映射为准并叠加 transform_type。
            input_mappings = self._load_input_mappings(
                algorithm_type, getattr(api_config, 'id', None))

            create_task_data = {}
            for field_code, field_def in api_input_fields.items():
                transform = field_def.get('transform', 'none') if isinstance(field_def, dict) else 'none'
                mapping = input_mappings.get(field_code) or {}
                source_code = mapping.get('source_param') or field_code
                value = param_sources.get(source_code)
                if mapping.get('transform_type'):
                    transform = mapping['transform_type']
                if value is not None:
                    transform_func = _transforms.get(transform, lambda x: x)
                    try:
                        create_task_data[field_code] = transform_func(value)
                    except Exception:
                        create_task_data[field_code] = value

            if vendor and 'vendor' not in create_task_data:
                create_task_data['vendor'] = vendor

            if 'audio_path' not in create_task_data:
                create_task_data['audio_path'] = audio_path

            self._log(level='DEBUG', content=f"创建任务请求数据: {json.dumps(create_task_data, ensure_ascii=False)}",
                      task_id=task_id, api_config=api_config)

            create_task_result = create_task_driver.execute(create_task_data)

            result_for_log = create_task_result.copy()
            if 'raw_response' in result_for_log and isinstance(result_for_log['raw_response'], str):
                try:
                    result_for_log['raw_response'] = json.loads(result_for_log['raw_response'])
                except Exception as _e:
                    _logger.debug("raw_response JSON parse failed: %s", _e)

            self._log(level='DEBUG', content=f"创建任务响应结果: {json.dumps(result_for_log, ensure_ascii=False)}",
                      task_id=task_id, api_config=api_config)

            if not create_task_result['success']:
                biz_code = create_task_result.get('biz_code')
                biz_msg = create_task_result.get('biz_msg')
                if biz_code is not None:
                    error_msg = f"创建任务失败: BizError[{biz_code}] - {biz_msg}"
                elif create_task_result['error']:
                    error_msg = f"创建任务失败: {create_task_result['error']}"
                else:
                    error_msg = f"创建任务失败: HTTP {create_task_result['status_code']} - {create_task_result['raw_response']}"
                self._log('ERROR', error_msg, task_id, api_config=api_config)
                raise Exception(error_msg)

            api_task_id = create_task_result.get('json', {}).get('data', {}).get('task_id')
            if not api_task_id:
                error_msg = "创建任务成功，但未返回task_id"
                self._log('ERROR', error_msg, task_id, api_config=api_config)
                raise Exception(error_msg)

            self._log('INFO', f"创建任务成功，task_id: {api_task_id}", task_id, api_config=api_config)
            return api_task_id
        finally:
            release_base_url(selected_url)

    def wait_for_completion(self, task_id, api_task_id, api_config, api_specific_config, api_paths,
                            select_base_url, release_base_url, total_audio_duration,
                            algorithm_type=None):
        """异步轮询等待任务完成"""
        # 轮询参数改为从 config_manager 读取，支持运行时配置化（保留降级默认值）
        dynamic_max_wait_time = total_audio_duration * 1.5
        default_max_wait_time = config_manager.get_value('api_test', 'max_wait_time', 43200)
        max_wait_time = min(dynamic_max_wait_time, default_max_wait_time)
        poll_interval = config_manager.get_value('api_test', 'poll_interval', 5)
        # 最大等待时间下限：保证至少能完成一次状态查询
        max_wait_time = max(max_wait_time, 30)
        max_wait_time = max(max_wait_time, poll_interval * 2)
        start_wait_time = time.time()
        task_status = 'running'

        self._log(level='INFO',
                  content=f"开始等待任务 {api_task_id} 完成，最大等待时间: {max_wait_time}秒，轮询间隔: {poll_interval}秒",
                  task_id=task_id, api_config=api_config)

        while True:
            self._executor._handle_control(task_id)
            elapsed_time = time.time() - start_wait_time
            if elapsed_time > max_wait_time:
                error_msg = f"任务 {api_task_id} 执行超时，已等待 {elapsed_time:.0f}秒"
                self._log('ERROR', error_msg, task_id, api_config=api_config)
                raise Exception(error_msg)

            selected_url = select_base_url()
            get_status_url = f"{selected_url}{api_paths['get_status'].replace('{task_id}', api_task_id)}"

            try:
                self._log(level='INFO',
                          content=f"查询任务状态: {get_status_url} (已等待: {elapsed_time:.0f}秒)",
                          task_id=task_id, api_config=api_config)
                get_status_driver = vendor_adapter_registry.create_from_config(
                    api_config, api_specific_config, algorithm_type=algorithm_type,
                    endpoint=get_status_url)
                get_status_result = get_status_driver.execute({'task_id': api_task_id}, method='GET')

                if not get_status_result['success']:
                    biz_code = get_status_result.get('biz_code')
                    biz_msg = get_status_result.get('biz_msg')
                    status_code = get_status_result.get('status_code', 0)

                    if biz_code is not None:
                        error_msg = f"查询任务状态失败: BizError[{biz_code}] - {biz_msg}"
                    elif get_status_result['error']:
                        error_msg = f"查询任务状态失败: {get_status_result['error']}"
                    else:
                        error_msg = f"查询任务状态失败: HTTP {status_code} - {get_status_result['raw_response']}"

                    if status_code in [400, 404, 500] or biz_code in [400, 404]:
                        self._log('ERROR', f"查询任务状态永久失败，终止等待: {error_msg}", task_id, api_config=api_config)
                        raise Exception(f"任务 {api_task_id} 查询失败: {error_msg}")
                    else:
                        self._log('WARNING', f"查询任务状态失败，将重试: {error_msg}", task_id, api_config=api_config)
                        continue

                status_data = get_status_result.get('json', {}).get('data', {})
                if not status_data:
                    status_data = get_status_result.get('json', {})
                task_status = status_data.get('status', 'running')
                progress = status_data.get('progress', 0)

                self._log(level='INFO',
                          content=f"任务 {api_task_id} 状态: {task_status}, 进度: {progress}%",
                          task_id=task_id, api_config=api_config)

                if task_status in ['completed', 'success', 'failed', 'error', 'pending']:
                    break
            finally:
                release_base_url(selected_url)

            self._log(level='INFO', content=f"等待 {poll_interval} 秒后再次查询任务状态", task_id=task_id)
            sleep_end = time.time() + poll_interval
            while time.time() < sleep_end:
                self._executor._handle_control(task_id)
                time.sleep(min(0.5, sleep_end - time.time()))

        if task_status in ['failed', 'error', 'pending']:
            error_msg = f"任务 {api_task_id} 执行失败，状态: {task_status}"
            self._log('ERROR', error_msg, task_id=task_id)
            return start_wait_time, False, error_msg

        return start_wait_time, True, None

    def get_final_result(self, task_id, api_task_id, api_config, api_specific_config, api_paths, select_base_url, release_base_url, algorithm_type=None):
        """查询最终结果"""
        self._executor._handle_control(task_id)
        self._log(level='INFO', content=f"任务 {api_task_id} 执行完成，开始查询最终结果",
                  task_id=task_id, api_config=api_config)

        selected_url = select_base_url()
        get_final_result_url = f"{selected_url}{api_paths['get_final_result'].replace('{task_id}', api_task_id)}"
        self._log(level='INFO', content=f"查询最终结果: {get_final_result_url}",
                  task_id=task_id, api_config=api_config)

        try:
            driver = vendor_adapter_registry.create_from_config(
                api_config, api_specific_config, algorithm_type=algorithm_type,
                endpoint=get_final_result_url)
            final_result_result = driver.execute({'task_id': api_task_id}, method='GET')
            if not final_result_result['success']:
                biz_code = final_result_result.get('biz_code')
                biz_msg = final_result_result.get('biz_msg')
                if biz_code is not None:
                    error_msg = f"查询最终结果失败: BizError[{biz_code}] - {biz_msg}"
                elif final_result_result['error']:
                    error_msg = f"查询最终结果失败: {final_result_result['error']}"
                else:
                    error_msg = f"查询最终结果失败: HTTP {final_result_result['status_code']} - {final_result_result['raw_response']}"
                self._log('ERROR', error_msg, task_id, api_config=api_config)
                raise Exception(error_msg)

            self._log('INFO', "查询最终结果成功", task_id, api_config=api_config)
            return final_result_result
        finally:
            release_base_url(selected_url)

    def get_frame_results(self, task_id, api_task_id, api_config, api_specific_config, api_paths, select_base_url, release_base_url, algorithm_type=None):
        """查询帧结果（可选，仅用于调试）"""
        try:
            selected_url = select_base_url()
            url = f"{selected_url}{api_paths['get_frame_results'].replace('{task_id}', api_task_id)}"
            self._log('INFO', f"查询帧结果: {url}", task_id, api_config=api_config)
            driver = vendor_adapter_registry.create_from_config(
                api_config, api_specific_config, algorithm_type=algorithm_type,
                endpoint=url)
            result = driver.execute({'page': 1, 'page_size': 5}, method='GET')
            if result['success']:
                count = len(result.get('json', {}).get('data', []))
                self._log('INFO', f"查询帧结果成功，共获取 {count} 帧", task_id, api_config=api_config)
            else:
                self._log('WARNING', f"查询帧结果失败 (非致命): {result['error']}", task_id, api_config=api_config)
        except Exception as e:
            self._log('WARNING', f"查询帧结果异常 (非致命): {str(e)}", task_id, api_config=api_config)
        finally:
            release_base_url(selected_url)

    def delete_task(self, task_id, api_task_id, api_config, api_specific_config, api_paths, select_base_url, release_base_url, algorithm_type=None):
        """删除远程任务"""
        try:
            selected_url = select_base_url()
            url = f"{selected_url}{api_paths['delete_task'].replace('{task_id}', api_task_id)}"
            self._log('INFO', f"删除远程任务: {url}", task_id, api_config=api_config)
            driver = vendor_adapter_registry.create_from_config(
                api_config, api_specific_config, algorithm_type=algorithm_type,
                endpoint=url)
            result = driver.execute({}, method='DELETE')
            if result['success']:
                self._log('INFO', f"删除远程任务成功: {api_task_id}", task_id, api_config=api_config)
            else:
                self._log('WARNING', f"删除远程任务失败 (非致命): {result.get('error')}", task_id, api_config=api_config)
        except Exception as e:
            self._log('WARNING', f"删除远程任务异常 (非致命): {str(e)}", task_id, api_config=api_config)
        finally:
            release_base_url(selected_url)

    def extract_final_result(self, task_id, final_result_result, algorithm_type='translation',
                             api_id=None, device_id=None):
        """提取最终结果 — 使用字段映射器动态获取字段

        ``api_id`` / ``device_id`` 传入时输出声明 / 参数 / 映射都按对应实例级
        作用域取（实例级行覆盖算法级、未覆盖键回落）；不传时与改动前一致
        （算法级默认）。
        """
        # 通过 ACL 仓储获取字段定义与参数，内联实现 get_reference_field_codes + get_api_output_fields 逻辑
        field_mappings = dto_to_dict(_algo_acl.get_field_mappings(
            algorithm_type, api_id=api_id, device_id=device_id)) or {}

        # 内联实现 get_reference_field_codes 逻辑
        device_params = [dto_to_dict(d) for d in
                         _algo_acl.get_device_params(algorithm_type, device_id=device_id)]
        api_params = [dto_to_dict(d) for d in _algo_acl.get_api_params(algorithm_type, api_id=api_id)]
        all_params = device_params + api_params
        field_codes = {
            'reference': [],
            'input_reference': None,
            'output_reference': None,
            'input_field': None,
            'output_field': None,
        }
        for param in all_params:
            code = param.get('code', '')
            param_type = param.get('param_type', '')
            ui_group = param.get('ui_group', '')
            if param_type == 'reference':
                field_codes['reference'].append(code)
                if ui_group == 'input':
                    field_codes['input_reference'] = code
                elif ui_group == 'output':
                    field_codes['output_reference'] = code
            if 'input' in code.lower() and not field_codes['input_field']:
                field_codes['input_field'] = code
            if 'output' in code.lower() or 'result' in code.lower():
                if not field_codes['output_field']:
                    field_codes['output_field'] = code
        for comp_type in ['device', 'api', 'evaluation']:
            comp_mappings = [dto_to_dict(d) for d in _algo_acl.get_param_mapping(
                algorithm_type, comp_type, api_id=api_id, device_id=device_id)]
            for mapping in comp_mappings:
                direction = mapping.get('source_direction', mapping.get('direction', 'output'))
                target_key = mapping.get('target_param', mapping.get('source_param'))
                if direction == 'output' and not field_codes.get('output_field'):
                    field_codes['output_field'] = target_key
                elif direction == 'input' and not field_codes.get('input_field'):
                    field_codes['input_field'] = target_key

        output_field = field_codes.get('output_field')
        input_field = field_codes.get('input_field')

        final_json = final_result_result.get('json', {})
        if not isinstance(final_json, dict):
            final_json = {}
        final_data = final_json.get('data', {})
        if not isinstance(final_data, dict):
            final_data = {}

        if not final_data and final_result_result.get('raw_response'):
            try:
                import ast
                raw_json = ast.literal_eval(final_result_result['raw_response'])
                if isinstance(raw_json, dict):
                    final_json = raw_json
                    final_data = raw_json.get('data', {}) or {}
            except Exception as e:
                self._log('WARNING', f"解析raw_response失败: {str(e)}", task_id=task_id)

        # 输出字段提取（INT-1747 / C2，C0 §9.2 §9.3）：声明表优先，
        # field_path 在厂商原始响应上按路径取值；零声明才走 meta 解析器兜底。
        values, source = extract_api_output_fields(
            field_mappings, final_json, flat_source=final_data,
            fallback_values={key: final_result_result.get(key)
                             for key in META_FALLBACK_KEYS},
        )

        algo_results = {}
        if source == SOURCE_DECLARED:
            declared_defs = get_api_output_field_defs(field_mappings)
            output_field_keys = list(values.keys())
            for key in output_field_keys:
                definition = declared_defs.get(key) or {}
                if not definition.get('field_path') and key in final_data:
                    # 存量口径：无 field_path 按 param_code 取 json.data 顶层键
                    algo_results[key] = final_data[key]
                    continue
                value = values.get(key)
                if value is None and input_field and key == output_field:
                    for candidate in [output_field, 'result']:
                        if candidate in final_data:
                            algo_results[key] = final_data[candidate]
                            break
                    if key in algo_results:
                        continue
                if value is not None:
                    algo_results[key] = value

            for key in output_field_keys:
                if key not in algo_results:
                    algo_results[key] = ''
        elif source == SOURCE_META_FALLBACK:
            self._log('WARNING',
                      f"算法类型 {algorithm_type} 无 API 输出声明，"
                      f"按 meta 解析器兜底提取: {sorted(values.keys())}",
                      task_id=task_id)
            algo_results = dict(values)

        latency = final_result_result['latency']
        # 评估映射（INT-1746 / C1，C0 裁定 1）：单轮与多轮/Realtime 共用同一
        # 映射入口——把 param_code 键换成 param_mappings 的 target_param，
        # 与 rounds[i].output 同构；零映射按全等兜底（键不变）。
        # transform_type（INT-1749）：映射后的 target_param 值在落轮次 output
        # 之前批量变换一次（评估侧不再变换）；单轮结果无轮次时同样落
        # rounds[0].output，故变换点放在本入口。
        eval_output = build_eval_output(
            field_mappings, algo_results,
            log=lambda level, msg: self._log_eval_output(level, msg, task_id))
        return EvalOutputTransformService.apply(
            eval_output, get_output_transform_types(field_mappings),
            _algo_acl), latency

    def _log_eval_output(self, level, message, task_id=None):
        """评估映射兜底日志：走执行器 _log（任务日志可见），替身无执行器时退模块日志。"""
        executor = getattr(self, '_executor', None)
        log_fn = getattr(executor, '_log', None)
        if callable(log_fn):
            log_fn(level, message, task_id=task_id)
        else:
            _logger.log(logging.getLevelName(level) if isinstance(level, str)
                        else level, message)
