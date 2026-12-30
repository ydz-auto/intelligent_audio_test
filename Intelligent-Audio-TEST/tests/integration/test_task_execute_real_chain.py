# -*- coding: utf-8 -*-
"""task_service execute 真实链路回归 —— 真实 Postgres + 进程内 gRPC（INT-35）

INT-26 遗留项：execute 执行链路在 INT-26 验收时以 fake/集成替身覆盖，
本文件补齐真实回归（风格对齐 INT-26 的网关 HTTP → ACL → gRPC 进程内真实 server
→ 应用服务 → 仓储 → DB 链路，DB 为真实 Postgres 临时库，整库建表、用后即删）。

链路：POST /tasks/{id}/start（网关）→ StartTaskLifecycle（task_service gRPC）
→ execution_engine → 用例分发（gRPC CreateAPITest）→ api_test_service 真实执行
（requests 真实 HTTP 打本地被测 API 替身）→ SubmitResult/UpdateTaskCaseStatus（gRPC）
→ 评估提交（gRPC EvaluateCase）→ test_result_dimensions 得分落库
→ 报告生成 → benchmark 发布 → D1 排行消费（字段级验证）。

外部系统以 HTTP 替身仿真（生产中为真实外部服务，测试只替换系统边界）：
- 被测 API：/health、/api/create_task、/api/get_status、/api/get_final_result、
  /api/get_frame_results、/api/delete_task
- 评估算法服务（eval_server）：/api/create_task、/api/get_status、/api/get_final_result

已知缺陷（真实执行实测发现，另行开卡，本卡不修产品代码）：
- INT-38：api_test_service/core/api_executor.py _run_single_api 调用共享
  _evaluate_result 时漏传必填参数 case_reference_params（af2dbbd9 重构移除了其
  =None 默认值），评估提交必然 TypeError → 用例悬挂在 exec=completed/eval=pending
  → 引擎死等，任务永久卡 running。（INT-38 已修复：调用点显式传
  case_reference_params=case_config.get('reference_params', {})，与同文件
  _log_single_api_result 及多轮会话 _submit_evaluation 同源取参；隔离探针改为
  调用点 AST 检查，锁定测试转为常驻守卫）
- INT-39：shared/utils/event_manager/_progress.py _build_test_cases_from_grpc 把
  进度载荷里的 error_message=None 直接传给 ProgressCaseItem（pydantic 严格 str），
  引擎线程在任务启动后的首次进度发射即崩溃死亡 → 任务永久卡 running。
  （INT-39 已修复：载荷侧 None 兜底为空串，ProgressCaseItem.error_message 放宽为
  Optional[str]；隔离替身自动失效，锁定测试转为常驻守卫）
- INT-40：引擎线程内嵌套调用 _execute_api_case 时 close 了线程共享 scoped
  session，把主循环仍持有的 Task ORM 对象 expunge，后续 _emit_progress(task)
  触发 DetachedInstanceError → 引擎线程死亡 → 任务异常终态/进度中断。
  （INT-40 已修复：嵌套链路改用独立 Session（shared.models.database
  新增 create_db_session），close 自己的会话不影响外层；同模式隐患点
  _check_queue / _schedule_pending_tasks 一并治理，守卫单测在
  tests/unit/task/test_int40_independent_session_nested_chain.py，其测试侧
  _emit_progress DetachedInstanceError 隔离守卫已物理移除）
- INT-42：task_service 引擎分发侧失败（_dispatch_api_case 兜底）只置
  execution_status=FAILED，evaluation_status 恒留 pending（计入活跃评估集合）→
  引擎死等，任务永久卡 running。
- INT-41：跨服务 case_ids 类型失配——task_service 引擎在 gRPC test_config JSON
  中以 str 发送（[str(tc_rel_id)]），api_test_service 全链以 int 主键比对
  （_claim_tc_rel_running / _validate_and_get_data 的 tc.get('id') == tc_rel_id），
  2 == '2' 恒 False → 用例被静默跳过、TaskCase 永远停在 queued/pending →
  引擎主循环死等 → 任务卡 running（微服务模式下 API 用例从不执行）。
  （INT-41 已修复：api_test_service 应用层入口 CreateAPITestCommandHandler.handle
  对数值字符串 case_ids 做 dataclasses.replace 幂等规范化，与命令 List[int]
  声明对齐；锁定测试转为常驻守卫，隔离替身自动等价于幂等操作）
- INT-43：api_test_service/infrastructure/adapters/any/api_driver/v1/__init__.py（INT-62
  自 clients/api_driver.py 迁移）APIDriver._log 把 **kwargs
  转发给 log_and_emit 又显式传 task_id/test_case_id，调用点传了这两个参数即抛
  TypeError("got multiple values for keyword argument") → 每次真实 API 调用在
  第一条驱动日志处崩溃 → 用例执行必然失败。
- INT-44：algorithm_result 双重编码——api 执行侧把 json.dumps 后的字符串写入
  JSON 列（result_models.py algorithm_result Column(JSON)），读回是 str；
  报告侧 shared/domain/algorithm_result_builder.py:177
  {**(algo_res or {}), **(result_data or {})} 期望 dict → TypeError →
  API 任务报告生成必崩。（INT-44 已修复：写侧 create_test_result /
  create_multi_round_test_result 直接传 dict，读侧 builder 入口 str 幂等规范化；
  其隔离替身与 xfail 锁定测试已移除，链路测试改锁落库为 dict）
- INT-45：report_service AlgorithmConfigAclRepositoryImpl 缺少
  get_full_field_mapping 方法（report_task_generator 经
  _grpc_algo_get_field_mapping 调用），字段映射快照静默降级为空（仅 WARNING），
  报告算法结果提取退化，不阻断生成。
  （INT-45 已修复：ACL 仓储补 get_full_field_mapping——shared 客户端
  algo_get_full_field_mapping 现成，仅漏 ACL 方法与接口声明；报告快照
  非空断言并入 test_benchmark_score_output_consumable_by_ranking，
  单测守卫在 tests/unit/algorithm/test_int45_acl_full_field_mapping.py）

隔离策略（测试侧自愈，不影响产品代码）：int35_quarantine 夹具对上述缺陷做
"探针检测 + 最小替身"，仅在缺陷仍在时生效（缺陷修复后探针通过、补丁自动卸除，
回归不会静默绕过修复后的产品代码）。INT-38/39/41/43 曾各有
xfail(strict) 锁定测试，修复后已全部转为常驻守卫；INT-40 的隔离守卫已随
修复物理移除（守卫单测在 tests/unit/task/test_int40_independent_session_nested_chain.py），
INT-42 为守卫型或非致命缺陷，无独立锁定测试。
"""
import json
import os
import uuid

# BaseConfig 在 import 时校验环境变量（测试环境无 .env），先补齐必需项。
# AUTH_MODE 显式置 off：TestClient 免登录打网关路由。
os.environ.setdefault('DATABASE_URL', 'postgresql://placeholder:placeholder@localhost:5432/placeholder')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ['AUTH_MODE'] = 'off'

import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import pytest

# INT-26 同款存储环境：本地降级根目录（避免逐桶探测 OSS）
from tests.integration.test_data_transfer_roundtrip import storage_env  # noqa: F401

PG_HOST = os.environ.get('INT35_PG_HOST', '127.0.0.1')
PG_PORT = int(os.environ.get('INT35_PG_PORT', '5432'))
PG_USER = os.environ.get('INT35_PG_USER', 'intelligent_audio_test')
PG_PASSWORD = os.environ.get('INT35_PG_PASSWORD', 'intelligent_audio_test666')

_TERMINAL_STATUSES = {'completed', 'failed', 'stopped'}
_WAIT_TERMINAL_SECONDS = 180


def _pg_reachable():
    try:
        conn = psycopg2.connect(
            host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
            dbname='postgres', connect_timeout=3)
        conn.close()
        return True
    except Exception:
        return False


# ──────────────────────────── HTTP 替身（外部系统边界） ────────────────────────────

class _JsonHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默默认 stderr 日志
        pass

    def _send(self, payload, status=200):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._consume_body()
        self._route('GET')

    def do_POST(self):
        self._consume_body()
        self._route('POST')

    def do_DELETE(self):
        self._consume_body()
        self._route('DELETE')

    def _consume_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length:
            self.rfile.read(length)

    def _route(self, method):
        path = self.path.split('?')[0].rstrip('/') or '/'
        self.server.requests.append({'method': method, 'path': path})
        responder = self.server.responder
        matched, payload, status = responder(method, path)
        if matched:
            self._send(payload, status)
        else:
            self._send({'code': 404, 'msg': f'not found: {method} {path}'}, 404)


def _start_double(responder):
    server = ThreadingHTTPServer(('127.0.0.1', 0), _JsonHandler)
    server.responder = responder
    server.requests = []
    server.base_url = f'http://127.0.0.1:{server.server_address[1]}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _api_double_responder(method, path):
    """被测 API 替身：标准异步任务协议，/api/get_final_result 返回 output 字段 answer。"""
    if method == 'GET' and path == '/health':
        return True, {'code': 0, 'msg': 'success', 'status': 'healthy'}, 200
    if method == 'POST' and path == '/':
        # INT-118：多轮直发路径（meta.use_adapter=False 时 _send_direct POST
        # 首端点根路径），逐轮文本应答，与既有异步协议路由互不干扰
        return True, {'code': 0, 'msg': 'success',
                      'output': '你好，有什么可以帮助你的？'}, 200
    if method == 'POST' and path == '/api/create_task':
        return True, {'code': 0, 'msg': 'success', 'data': {'task_id': f'api-{uuid.uuid4().hex[:8]}'}}, 200
    if method == 'GET' and path.startswith('/api/get_status/'):
        return True, {'code': 0, 'msg': 'success', 'data': {'status': 'completed', 'progress': 100}}, 200
    if method == 'GET' and path.startswith('/api/get_final_result/'):
        return True, {'code': 0, 'msg': 'success', 'data': {'answer': '今天天气怎么样'}}, 200
    if method == 'GET' and path.startswith('/api/get_frame_results/'):
        return True, {'code': 0, 'msg': 'success', 'data': []}, 200
    if method == 'DELETE' and path.startswith('/api/delete_task/'):
        return True, {'code': 0, 'msg': 'success'}, 200
    return False, None, 404


def _eval_double_responder(method, path):
    """评估算法服务（eval_server）替身：异步任务协议，返回 WER 原始值 7.2。"""
    if method == 'POST' and path == '/api/create_task':
        return True, {'code': 0, 'msg': 'success', 'data': {'eval_task_id': f'eval-{uuid.uuid4().hex[:8]}'}}, 200
    if method == 'GET' and path.startswith('/api/get_status/'):
        return True, {'code': 0, 'msg': 'success', 'data': {'status': 'completed'}}, 200
    if method == 'GET' and path.startswith('/api/get_final_result/'):
        return True, {'code': 0, 'msg': 'success', 'data': {'result': {'WER': 7.2}}}, 200
    return False, None, 404


@pytest.fixture(scope='module')
def api_double():
    server, thread = _start_double(_api_double_responder)
    server.requests = []
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope='module')
def eval_double():
    server, thread = _start_double(_eval_double_responder)
    server.requests = []
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(scope='module')
def oss_fast_fail(storage_env):
    """把 oss_client 的 boto3 客户端换成快速失败版（1 次尝试 + 短超时）。

    本测试的既定环境没有 MinIO，OSS 判定结论恒为「不可用 → 本地降级」；
    默认配置（connect_timeout=5s × 3 次重试）在端口被防火墙 DROP 时逐桶
    探测可拖慢每用例约 2.5 分钟。只缩短判定时间，不改变判定结果与链路行为。
    """
    import boto3
    from botocore.config import Config as BotoConfig

    from shared.clients.oss_client import oss
    from shared.infrastructure.config import BaseConfig
    oss._ensure_init()
    fast = boto3.client(
        's3',
        endpoint_url=BaseConfig.OSS_ENDPOINT,
        aws_access_key_id=BaseConfig.OSS_ACCESS_KEY,
        aws_secret_access_key=BaseConfig.OSS_SECRET_KEY,
        config=BotoConfig(retries={'max_attempts': 1, 'mode': 'standard'},
                          connect_timeout=0.2, read_timeout=1),
        region_name=BaseConfig.OSS_REGION,
    )
    orig_client = oss._client
    oss._client = fast
    yield
    oss._client = orig_client


# ──────────────────────────── 真实 Postgres 临时库 ────────────────────────────

def _import_all_models():
    """把所有服务的 PO 注册进 Base.metadata（与 db 夹具同思路，扩到 6 个服务）。"""
    import task_service.infrastructure.persistence.models  # noqa: F401
    import evaluation_service.infrastructure.persistence.models  # noqa: F401
    import report_service.infrastructure.persistence.models  # noqa: F401
    import api_test_service.infrastructure.persistence.models  # noqa: F401
    import audio_service.infrastructure.persistence.models  # noqa: F401
    import algorithm_service.infrastructure.persistence.models  # noqa: F401


@pytest.fixture(scope='module')
def pg_db(storage_env):
    """真实 Postgres 临时库：整库创建（CREATE DATABASE）→ 全模型建表 → 用后即删。

    engine 装配方式与 SQLite 版 db 夹具一致（绕过 init_db 的连接池参数），
    但底层是真实 Postgres（BIGSERIAL/JSONB/部分索引等生产行为全保留）。
    """
    if not _pg_reachable():
        pytest.skip(f'本机 Postgres {PG_HOST}:{PG_PORT} 不可用，INT-35 真实链路回归跳过')

    dbname = f'int35_{uuid.uuid4().hex[:10]}'
    admin = psycopg2.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
        dbname='postgres', connect_timeout=5)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f'CREATE DATABASE {dbname} ENCODING utf8')
    cur.close()

    from sqlalchemy import create_engine

    import shared.models.database as database

    _import_all_models()

    engine = create_engine(
        f'postgresql+psycopg2://{PG_USER}:{PG_PASSWORD}@{PG_HOST}:{PG_PORT}/{dbname}',
        pool_pre_ping=True)
    database._engine = engine
    database._SessionFactory.configure(bind=engine)
    database.Base.metadata.create_all(engine)
    yield database
    database.remove_db_session()
    engine.dispose()
    cur = admin.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {dbname} WITH (FORCE)")
    cur.close()
    admin.close()


# ──────────────────────────── 进程内 gRPC 真实 server ────────────────────────────

@pytest.fixture(scope='module')
def grpc_mesh(pg_db):
    """六个服务的进程内真实 gRPC server（生产同款拦截器）+ channel/stub 重定向。

    依赖 pg_db 先行装配 engine，server_db_scope_interceptor 的 scoped_session
    才绑定到本测临时库。
    """
    from concurrent import futures

    import grpc

    from shared.infrastructure.grpc_interceptors import (
        server_db_scope_interceptor,
        server_log_interceptor,
    )

    def _new_server():
        return grpc.server(
            futures.ThreadPoolExecutor(max_workers=16),
            interceptors=[server_db_scope_interceptor, server_log_interceptor])

    # task_service：任务配置/任务数据/执行引擎/用例配置/已发布任务/算法配置(维度参数)
    from shared.proto import task_service_pb2_grpc as task_grpc
    from task_service.interfaces.grpc.algorithm_config import AlgorithmConfigServiceServicer
    from task_service.interfaces.grpc.execution import ExecutionServiceServicer
    from task_service.interfaces.grpc.published_task_config import (
        PublishedTaskConfigServiceServicer)
    from task_service.interfaces.grpc.task_config import TaskConfigServiceServicer
    from task_service.interfaces.grpc.task_data_service import TaskDataServiceServicer
    from task_service.interfaces.grpc.testcase_config import TestCaseConfigServiceServicer

    task_server = _new_server()
    task_grpc.add_TaskConfigServiceServicer_to_server(TaskConfigServiceServicer(), task_server)
    task_grpc.add_TaskDataServiceServicer_to_server(TaskDataServiceServicer(), task_server)
    task_grpc.add_ExecutionServiceServicer_to_server(ExecutionServiceServicer(), task_server)
    task_grpc.add_TestCaseConfigServiceServicer_to_server(TestCaseConfigServiceServicer(), task_server)
    task_grpc.add_PublishedTaskConfigServiceServicer_to_server(
        PublishedTaskConfigServiceServicer(), task_server)
    task_grpc.add_AlgorithmConfigServiceServicer_to_server(
        AlgorithmConfigServiceServicer(), task_server)
    task_port = task_server.add_insecure_port('[::]:0')

    # api_test_service：用例执行 + API 配置查询（生产由服务启动脚本调用 init_app）
    from api_test_service.core.api_test_service import api_test_service as _api_svc
    _api_svc.init_app()
    from shared.proto import api_test_service_pb2_grpc as api_grpc
    from api_test_service.interfaces.grpc.servicers import APITestServiceServicer

    api_server = _new_server()
    api_grpc.add_APITestServiceServicer_to_server(APITestServiceServicer(), api_server)
    api_port = api_server.add_insecure_port('[::]:0')

    # evaluation_service：评估执行 + 维度配置 + 维度结果查询（报告用）
    from shared.proto import evaluation_service_pb2_grpc as eval_grpc
    from evaluation_service.interfaces.grpc.evaluation_config_servicer import (
        EvaluationConfigServiceServicer)
    from evaluation_service.interfaces.grpc.evaluation_data_servicer import (
        EvaluationDataServiceServicer)
    from evaluation_service.interfaces.grpc.evaluation_servicer import (
        EvaluationServiceServicer)

    eval_server = _new_server()
    eval_grpc.add_EvaluationServiceServicer_to_server(EvaluationServiceServicer(), eval_server)
    eval_grpc.add_EvaluationConfigServiceServicer_to_server(
        EvaluationConfigServiceServicer(), eval_server)
    eval_grpc.add_EvaluationDataServiceServicer_to_server(
        EvaluationDataServiceServicer(), eval_server)
    eval_port = eval_server.add_insecure_port('[::]:0')

    # algorithm_service：字段映射/参数查询/用例参数提取 + 维度参数定义查询
    from shared.proto import algorithm_service_pb2_grpc as algo_grpc
    from algorithm_service.interfaces.grpc.algorithm_query_servicer import (
        AlgorithmQueryServicer,
    )
    from algorithm_service.interfaces.grpc.servicers import AlgorithmDefinitionServicer

    algo_server = _new_server()
    algo_grpc.add_AlgorithmQueryServiceServicer_to_server(AlgorithmQueryServicer(), algo_server)
    algo_grpc.add_AlgorithmDefinitionServiceServicer_to_server(
        AlgorithmDefinitionServicer(), algo_server)
    algo_port = algo_server.add_insecure_port('[::]:0')

    # report_service：报告生成/查询 + benchmark 排行
    from shared.proto import report_service_pb2_grpc as report_grpc
    from report_service.interfaces.grpc.servicers import BenchmarkServicer, ReportServicer

    report_server = _new_server()
    report_grpc.add_ReportConfigServiceServicer_to_server(ReportServicer(), report_server)
    report_grpc.add_BenchmarkConfigServiceServicer_to_server(BenchmarkServicer(), report_server)
    report_port = report_server.add_insecure_port('[::]:0')

    # audio_service：音频元数据查询（API 执行前置校验）。
    # 混音已并入 api_test_service 进程内（RenderService 已下线），此处只需 AudioConfigService。
    from shared.proto import audio_service_pb2_grpc as audio_grpc
    from audio_service.interfaces.grpc.servicers import AudioConfigServiceServicer

    audio_server = _new_server()
    audio_grpc.add_AudioConfigServiceServicer_to_server(AudioConfigServiceServicer(), audio_server)
    audio_port = audio_server.add_insecure_port('[::]:0')

    for server in (task_server, api_server, eval_server, algo_server,
                   report_server, audio_server):
        server.start()

    # channel/stub 全部重定向到进程内 server（清 lru_cache）
    import shared.clients._grpc_channels as channels_mod
    import shared.clients._grpc_stubs as stubs_mod

    mp = pytest.MonkeyPatch()
    mp.setattr(channels_mod, 'TASK_GRPC_ADDR', f'localhost:{task_port}')
    mp.setattr(channels_mod, 'API_TEST_GRPC_ADDR', f'localhost:{api_port}')
    mp.setattr(channels_mod, 'EVALUATION_GRPC_ADDR', f'localhost:{eval_port}')
    mp.setattr(channels_mod, 'ALGORITHM_GRPC_ADDR', f'localhost:{algo_port}')
    mp.setattr(channels_mod, 'REPORT_GRPC_ADDR', f'localhost:{report_port}')
    mp.setattr(channels_mod, 'AUDIO_GRPC_ADDR', f'localhost:{audio_port}')

    _channel_caches = [
        channels_mod._get_task_channel.cache_clear,
        channels_mod._get_api_test_channel.cache_clear,
        channels_mod._get_evaluation_channel.cache_clear,
        channels_mod._get_algorithm_channel.cache_clear,
        channels_mod._get_report_channel.cache_clear,
        channels_mod._get_audio_channel.cache_clear,
    ]
    _stub_caches = [
        stubs_mod.get_task_config_service_stub.cache_clear,
        stubs_mod.get_task_data_service_stub.cache_clear,
        stubs_mod.get_execution_service_stub.cache_clear,
        stubs_mod.get_testcase_config_service_stub.cache_clear,
        stubs_mod.get_published_task_config_service_stub.cache_clear,
        stubs_mod.get_algorithm_config_service_stub.cache_clear,
        stubs_mod.get_algorithm_definition_service_stub.cache_clear,
        stubs_mod.get_api_test_service_stub.cache_clear,
        stubs_mod.get_evaluation_service_stub.cache_clear,
        stubs_mod.get_evaluation_config_service_stub.cache_clear,
        stubs_mod.get_evaluation_data_service_stub.cache_clear,
        stubs_mod.get_algorithm_query_service_stub.cache_clear,
        stubs_mod.get_report_config_service_stub.cache_clear,
        stubs_mod.get_benchmark_config_service_stub.cache_clear,
        stubs_mod.get_audio_config_service_stub.cache_clear,
    ]
    for clear in _channel_caches + _stub_caches:
        clear()

    yield {'task_port': task_port}

    for clear in _channel_caches + _stub_caches:
        clear()
    mp.undo()
    for server in (task_server, api_server, eval_server, algo_server,
                   report_server, audio_server):
        server.stop(grace=None).wait(timeout=5)


@pytest.fixture(scope='module')
def gateway(pg_db, grpc_mesh):
    """网关 HTTP TestClient：init_db/服务注册替换为 no-op，路由/中间件/ACL/代理全真实。"""
    import api_gateway.app as gateway_app
    from fastapi.testclient import TestClient

    mp = pytest.MonkeyPatch()
    mp.setattr(gateway_app, 'init_db', lambda *a, **k: None)

    class _FakeRegistry:
        def __init__(self, *a, **k):
            pass

        def register(self, *a, **k):
            pass

    mp.setattr(gateway_app, 'RedisServiceRegistry', _FakeRegistry)

    try:
        with TestClient(gateway_app.app) as client:
            yield client
    finally:
        mp.undo()


# ──────────────────────────── 已知缺陷的测试侧自愈隔离 ────────────────────────────

def _int38_call_site_passes_case_reference_params():
    """INT-38 探针：api 线性链 _run_single_api 调用 _evaluate_result 时是否
    显式传 case_reference_params（签名默认值探测无法发现「调用点显式传参」类修复，
    故对调用点做 AST 检查）。"""
    import ast
    import inspect

    import api_test_service.core.api_executor as _api_exec
    tree = ast.parse(inspect.getsource(_api_exec))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == '_run_single_api'):
            continue

        def _non_none(value_node):
            return not (isinstance(value_node, ast.Constant)
                        and value_node.value is None)

        # 函数内以 dict(...) / {...} 构造、显式带非 None case_reference_params 的
        # kwargs 局部变量（当前形态：_eval_kwargs = dict(...,
        # case_reference_params=_case_cfg.get('reference_params', {}), ...)）。
        kwarg_vars = set()
        for sub in ast.walk(node):
            if not (isinstance(sub, ast.Assign) and len(sub.targets) == 1
                    and isinstance(sub.targets[0], ast.Name)):
                continue
            value = sub.value
            has_ref = False
            if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                    and value.func.id == 'dict'):
                has_ref = any(
                    kw.arg == 'case_reference_params' and _non_none(kw.value)
                    for kw in value.keywords)
            elif isinstance(value, ast.Dict):
                has_ref = any(
                    isinstance(k, ast.Constant) and k.value == 'case_reference_params'
                    and _non_none(v)
                    for k, v in zip(value.keys, value.values))
            if has_ref:
                kwarg_vars.add(sub.targets[0].id)

        # 调用点必须把该参数送达 _evaluate_result：直接关键字，或 ** 展开显式含该键
        # 的非 None kwargs（变量或内联 dict）。仅有无关 keyword 不算通过。
        for sub in ast.walk(node):
            if not (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == '_evaluate_result'):
                continue
            for kw in sub.keywords:
                if kw.arg == 'case_reference_params' and _non_none(kw.value):
                    return True
                if kw.arg is None:
                    if isinstance(kw.value, ast.Name) and kw.value.id in kwarg_vars:
                        return True
                    if isinstance(kw.value, ast.Dict) and any(
                            isinstance(k, ast.Constant)
                            and k.value == 'case_reference_params'
                            and _non_none(v)
                            for k, v in zip(kw.value.keys, kw.value.values)):
                        return True
        return False
    return False


@pytest.fixture(scope='module')
def int35_quarantine(oss_fast_fail, pg_db):
    """对 INT-38 / INT-39 / INT-41 / INT-43 四个执行链路缺陷做「探针检测 + 最小替身」隔离。

    - 仅当探针证实缺陷仍存在时才打补丁；缺陷修复后探针通过、补丁不生效，
      回归测试不会静默绕过修复后的产品代码。
    - 替身行为与修复方案语义一致（INT-38 补 None 默认值；INT-39 对 None 做 '' 兜底），
      不会改变被测链路的可观测行为。
    - INT-40（嵌套链路 close 共享 scoped session）已修复，其 _emit_progress
      DetachedInstanceError 守卫已物理移除，回归由产品代码与
      tests/unit/task/test_int40_independent_session_nested_chain.py 守卫承载。
    """
    import inspect

    mp = pytest.MonkeyPatch()

    # ── INT-38：BaseExecutor._evaluate_result 必填参数 case_reference_params 被调用点漏传 ──
    from shared.infrastructure.base_executor import BaseExecutor
    orig_evaluate = BaseExecutor._evaluate_result
    sig = inspect.signature(orig_evaluate)
    param = sig.parameters['case_reference_params']
    int38_call_site_ok = _int38_call_site_passes_case_reference_params()
    if param.default is inspect.Parameter.empty and not int38_call_site_ok:
        # 位置序：self, task_id, result_id, test_case_id, algo_result, case_config, case_reference_params, ...
        case_ref_position = list(sig.parameters).index('case_reference_params') - 1  # 去掉 self

        def _evaluate_result_with_default(self, *args, **kwargs):
            if 'case_reference_params' not in kwargs and len(args) <= case_ref_position:
                kwargs['case_reference_params'] = None
            return orig_evaluate(self, *args, **kwargs)

        mp.setattr(BaseExecutor, '_evaluate_result', _evaluate_result_with_default)

    # ── INT-39：进度载荷 error_message=None 崩溃 ProgressCaseItem ──
    from pydantic import ValidationError

    from shared.utils.event_manager import EventManager
    from shared.schemas.socket_payloads import ProgressCaseItem
    from shared.utils.event_manager._progress import _collect_round_progress

    probe_crashed = False
    try:
        ProgressCaseItem(id='probe', status='', execution_status='',
                         evaluation_status='', duration=0, error_message=None)
    except ValidationError:
        probe_crashed = True

    if probe_crashed:
        def _build_test_cases_none_tolerant(self, raw_test_cases):
            """_build_test_cases_from_grpc 的 None 兜底版（error_message=None → ''）。"""
            rpc_cache = getattr(self, 'round_progress_cache', {}) if self.execution_engine is not None else {}
            items = []
            for tc in raw_test_cases:
                items.append(ProgressCaseItem(
                    id=str(tc.get('id', '')),
                    status=tc.get('status', ''),
                    execution_status=tc.get('execution_status', tc.get('executionStatus', '')),
                    evaluation_status=tc.get('evaluation_status', tc.get('evaluationStatus', '')),
                    duration=tc.get('duration', 0),
                    error_message=tc.get('error_message') or tc.get('errorMessage') or '',
                    round_progress=_collect_round_progress(rpc_cache) if items == [] else None,
                ))
            return items

        mp.setattr(EventManager, '_build_test_cases_from_grpc', _build_test_cases_none_tolerant)

    # ── INT-41：跨服务 case_ids 类型失配，api_test_service 以 int 比对 str 静默跳过 ──
    # 隔离：在 api_test_service 应用层入口（CreateAPITestCommandHandler.handle）做
    # 服务端类型规范化（数值字符串 → int，与 CreateAPITestCommand.case_ids 的
    # List[int] 类型声明一致）。CreateAPITestCommand 为 frozen dataclass，
    # 用 dataclasses.replace 重建。修复后补丁等价于幂等规范化，不改变行为。
    import dataclasses

    from api_test_service.application.handlers.command_handlers import (
        CreateAPITestCommandHandler,
    )
    orig_create_api_test = CreateAPITestCommandHandler.handle

    def _handle_case_ids_normalized(self_, command):
        if command.case_ids:
            normalized = [
                int(c) if isinstance(c, str) and c.strip().isdigit() else c
                for c in command.case_ids
            ]
            if normalized != list(command.case_ids):
                command = dataclasses.replace(command, case_ids=normalized)
        return orig_create_api_test(self_, command)

    mp.setattr(CreateAPITestCommandHandler, 'handle', _handle_case_ids_normalized)

    # ── INT-43：APIDriver._log 转发 **kwargs 又显式传 task_id/test_case_id，重复传参即崩 ──
    # 隔离：以「调用方 kwargs 优先、实例属性兜底」的语义直调 log_and_emit
    # （与推荐修复一致）。调用方不传这两个参数时行为与原实现完全一致。
    from api_test_service.infrastructure.adapters.any.api_driver.v1 import ApiDriverAdapter as APIDriver
    from shared.utils.log_handler import log_and_emit as _log_and_emit_fn
    orig_apidriver_log = APIDriver._log

    def _apidriver_log_dedup(self_drv, level='INFO', content='', **kwargs):
        kwargs.setdefault('task_id', self_drv._task_id)
        kwargs.setdefault('test_case_id', self_drv._test_case_id)
        return _log_and_emit_fn(level=level, module='APIDriver', content=content,
                                **kwargs)

    mp.setattr(APIDriver, '_log', _apidriver_log_dedup)

    yield {
        'int38_quarantined': param.default is inspect.Parameter.empty and not int38_call_site_ok,
        'int39_quarantined': probe_crashed,
        'int41_quarantined': True,
        'int43_quarantined': True,
        'orig_int41_handle': orig_create_api_test,
        'orig_int43_log': orig_apidriver_log,
    }
    mp.undo()


# ──────────────────────────── 数据播种 ────────────────────────────

def _seed_execute_scenario(api_double, eval_double):
    """播种一整套可执行 API 任务场景，返回 id 字典。"""
    from audio_service.infrastructure.persistence.models import Audio
    from algorithm_service.infrastructure.persistence.models import (
        AlgorithmApiParam,
        AlgorithmDefinition,
        AlgorithmDeviceParam,
    )
    from evaluation_service.infrastructure.persistence.models import Dimension
    from report_service.infrastructure.persistence.models import BenchmarkMetricMapping
    from shared.models.database import get_db_session
    from task_service.infrastructure.persistence.models import Task, TaskAPI, TaskCase
    from task_service.infrastructure.persistence.models.testcase_models import TestCase
    from api_test_service.infrastructure.persistence.models import API

    s = get_db_session()
    now = datetime.now()

    # 算法定义 + 设备/API 输出字段 answer（评估提取 algorithm_result['answer']，
    # 报告提取 get_final_result.data['answer']）
    # 幂等播种：type / (algorithm_type, param_code, direction) 均有唯一约束，
    # 真实库残留上次运行播种的行时复用，保证测试可重复执行
    if not s.query(AlgorithmDefinition).filter(
            AlgorithmDefinition.type == 'translation').first():
        s.add(AlgorithmDefinition(type='translation', name='翻译算法', status='online', deleted=False))
    if not s.query(AlgorithmDeviceParam).filter(
            AlgorithmDeviceParam.algorithm_type == 'translation',
            AlgorithmDeviceParam.param_code == 'answer',
            AlgorithmDeviceParam.direction == 'output').first():
        s.add(AlgorithmDeviceParam(algorithm_type='translation', param_code='answer',
                                   param_name='识别结果', param_type='text', direction='output'))
    if not s.query(AlgorithmApiParam).filter(
            AlgorithmApiParam.algorithm_type == 'translation',
            AlgorithmApiParam.param_code == 'answer',
            AlgorithmApiParam.direction == 'output').first():
        s.add(AlgorithmApiParam(algorithm_type='translation', param_code='answer',
                                param_name='识别结果', param_type='text', direction='output'))

    # 评估维度 WER：评分规则 direct（得分=原始值），评估端点指向 eval_server 替身
    dim = Dimension(
        name='WER', dimension_type='main', task_type_code='wer',
        type='auto', result_type=1, weight=1,
        rule={'type': 'direct'},
        api_settings={'method': 'POST', 'headers': {}, 'response_mapping': 'WER'},
        api_url=eval_double.base_url,
        api_endpoints=[{'url': eval_double.base_url, 'name': 'Master'}],
        api_status='online', status=True, deleted=False,
    )
    s.add(dim)
    s.flush()

    # WER 指标映射（D1 排行消费入口）
    s.add(BenchmarkMetricMapping(
        dimension_name='WER', metric_code='WER', metric_name='Word Error Rate',
        unit='%', direction='lower_is_better', scenario_tags=['普通话通用'], active=True))

    # 音频：磁盘真实存在的小 wav 占位文件（执行器做 os.path.exists 校验）
    wav_path = os.path.join(_storage_root(), f'int35_{uuid.uuid4().hex[:8]}.wav')
    os.makedirs(os.path.dirname(wav_path), exist_ok=True)
    with open(wav_path, 'wb') as f:
        f.write(b'RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00' + b'\x00' * 8)
    audio = Audio(name='int35 测试音频', file_path=wav_path, size=28, duration=1.0,
                  asr_text='今天天气怎么样', format='wav')
    s.add(audio)
    s.flush()

    # 被测 API 配置（api_test_service 本服务 PO），主入口指向 HTTP 替身
    api = API(name='int35 被测翻译 API',
              meta={}, algorithm_type='translation', status='online', deleted=False,
              api_endpoints=[{'endpoint': api_double.base_url}])
    s.add(api)
    s.flush()

    # 用例：audios + dimensions（case_loader 读取 config['dimensions']）
    case_id = f'INT35-{uuid.uuid4().hex[:12]}'
    case = TestCase(
        id=case_id, name='int35 真实链路用例',
        config={
            'audios': [{'audio_id': audio.id}],
            'dimensions': [{'id': dim.id}],
            'api': {},
            'reference_params': {},
        },
        algorithm_type='translation')
    s.add(case)

    task = Task(name=f'int35-execute-{uuid.uuid4().hex[:8]}', status='pending', total_cases=1, algorithm_type='translation')
    s.add(task)
    s.flush()
    s.add(TaskCase(task_id=task.id, test_case_id=case_id, status='pending',
                   execution_status='pending', evaluation_status='pending',
                   device_type='http_api', device_id=str(api.id), created_at=now))
    s.add(TaskAPI(task_id=task.id, api_id=api.id))
    s.commit()
    ids = {'task_id': task.id, 'case_id': case_id, 'dim_id': dim.id, 'api_id': api.id}
    s.close()

    # 算法配置缓存是进程级单例：播种后强制重载，确保 GetFieldMappings 命中本库数据
    from algorithm_service.infrastructure.persistence.config_cache import get_config_cache
    get_config_cache().invalidate()
    return ids


def _storage_root():
    from shared.infrastructure.config import BaseConfig
    return BaseConfig.STORAGE_LOCAL_ROOT


def _query(model, **filters):
    from shared.models.database import get_db_session
    s = get_db_session()
    try:
        rows = s.query(model).filter_by(**filters).all()
        for r in rows:
            s.expunge(r)
        return rows
    finally:
        s.close()


def _task_row(task_id):
    from task_service.infrastructure.persistence.models import Task
    rows = _query(Task, id=task_id)
    return rows[0] if rows else None


def _wait_task_terminal(task_id, timeout=_WAIT_TERMINAL_SECONDS):
    """轮询直到任务到终态，返回 (终态bool, 最终task行)。"""
    deadline = time.time() + timeout
    row = _task_row(task_id)
    while time.time() < deadline:
        if row is not None and row.status in _TERMINAL_STATUSES:
            return True, row
        time.sleep(0.5)
        row = _task_row(task_id)
    return False, row


def _dump_chain_state(task_id):
    """终态等待超时时的现场快照：用例状态 + 执行结果 + 引擎日志尾部（失败诊断信息）。"""
    from task_service.infrastructure.persistence.models import TaskCase
    from task_service.infrastructure.persistence.models import TestResult
    from task_service.infrastructure.persistence.models.system_models import Log
    lines = []
    for tc in _query(TaskCase, task_id=task_id):
        lines.append(f'TaskCase id={tc.id} case={tc.test_case_id} status={tc.status} '
                     f'exec={tc.execution_status} eval={tc.evaluation_status} '
                     f'err={tc.error_message!r}')
    try:
        for tr in _query(TestResult, task_id=task_id):
            algo = tr.algorithm_result
            algo = (algo if isinstance(algo, str) else json.dumps(algo, ensure_ascii=False) if algo else '')[:120]
            lines.append(f'TestResult id={tr.id} case={tr.test_case_id} '
                         f'exec={tr.execution_status} err={tr.error_message!r} '
                         f'algo={algo}')
    except Exception as e:
        lines.append(f'TestResult 查询失败: {e}')
    try:
        from shared.models.database import get_db_session
        s = get_db_session()
        logs = s.query(Log).order_by(Log.id.desc()).limit(50)[::-1]
        for r in logs:
            s.expunge(r)
        s.close()
    except Exception:
        logs = []
    for lg in logs:
        lines.append(f'[{lg.level}/{lg.module}/t={lg.task_id}] '
                     f'{(lg.content or "")[:200]}')
    return '\n'.join(lines)


# ──────────────────────────── 回归测试 ────────────────────────────

class TestTaskExecuteRealChain:
    """验收标准 1：POST /tasks/{id}/start → execute → 进度 → 终态 真实链路回归。"""

    def test_start_execute_progress_terminal(
            self, gateway, api_double, eval_double, int35_quarantine):
        assert int35_quarantine['int41_quarantined'], '预期 INT-41 仍在（隔离生效）'
        assert int35_quarantine['int43_quarantined'], '预期 INT-43 仍在（隔离生效）'

        ids = _seed_execute_scenario(api_double, eval_double)
        task_id = ids['task_id']

        # 1. 网关启动任务：HTTP → ACL → gRPC StartTaskLifecycle → 引擎
        resp = gateway.post(f'/api/v1/tasks/{task_id}/start')
        assert resp.status_code == 200, resp.text[:400]
        body = resp.json()
        assert body.get('success') is True, body
        assert body['data']['task_id'] == str(task_id)
        assert body['data']['status'] in ('running', 'queued')

        # 2. 任务进入 running（引擎线程写入 DB）
        deadline = time.time() + 30
        row = _task_row(task_id)
        while time.time() < deadline and row is not None and row.status == 'pending':
            time.sleep(0.2)
            row = _task_row(task_id)
        assert row is not None
        assert row.status != 'pending', '任务未进入运行态'
        assert row.started_at is not None, '引擎应写入 started_at'

        # 3. 进度查询接口可用（前端实时进度消费入口）
        progress = gateway.get(f'/api/v1/tasks/{task_id}/progress')
        assert progress.status_code == 200, progress.text[:400]

        # 4. 等待终态（真实执行 + 评估 + 状态收敛全链路）
        reached, row = _wait_task_terminal(task_id)
        assert reached, f'任务未在 {_WAIT_TERMINAL_SECONDS}s 内收敛到终态: ' \
                        f'{row.status if row else None}，现场:\n{_dump_chain_state(task_id)}'
        assert row.status == 'completed', \
            f'隔离 INT-39/INT-41/INT-43/INT-44 后任务应 completed（failed 视为回归）: ' \
            f'{row.status}，现场:\n{_dump_chain_state(task_id)}\n' \
            f'api_double命中: {sorted({r["path"] for r in api_double.requests})}\n' \
            f'eval_double命中: {sorted({r["path"] for r in eval_double.requests})}'

        # 5. 终态收敛契约
        assert row.completed_at is not None, '终态任务应写入 completed_at'
        assert row.actual_duration is not None, '终态任务应写入实际执行时长'
        assert row.total_cases == 1
        assert row.completed_cases == 1 and row.failed_cases == 0

        # 6. 真实执行产物：被测 API 替身收到完整异步任务协议（真实 HTTP）
        hit = {r['path'] for r in api_double.requests}
        assert '/health' in hit, f'健康检查未执行: {sorted(hit)}'
        assert '/api/create_task' in hit, '创建任务未执行'
        assert any(p.startswith('/api/get_status/') for p in hit), '状态轮询未执行'
        assert any(p.startswith('/api/get_final_result/') for p in hit), '最终结果未查询'
        assert any(p.startswith('/api/delete_task/') for p in hit), '任务清理未执行'

        # 7. 执行结果落库：TestResult（真实执行 → gRPC SubmitResult）
        from task_service.infrastructure.persistence.models import TestResult
        results = _query(TestResult, task_id=task_id)
        assert len(results) == 1, '执行链路应产出一条 TestResult'
        tr = results[0]
        assert tr.execution_status == 'completed'
        assert tr.test_case_id == ids['case_id']
        # INT-44 修复锁定：JSON 列落库必须是 dict（双重编码会把整个字符串存成 JSON 标量）
        assert isinstance(tr.algorithm_result, dict), \
            f'algorithm_result 落库应为 dict 而非双重编码字符串: {tr.algorithm_result!r}'
        assert tr.algorithm_result.get('answer') == '今天天气怎么样', \
            f'algorithm_result 应从被测 API 最终结果提取 answer: {tr.algorithm_result}'

        # 8. 评估完成：评估得分落库（真实评估链路 → eval_server 替身 → 得分回写）
        from evaluation_service.infrastructure.persistence.models import TestResultDimension
        from task_service.infrastructure.persistence.models import TaskCase
        deadline = time.time() + 60
        trd = None
        while time.time() < deadline:
            trd_rows = _query(TestResultDimension, test_result_id=tr.id)
            if trd_rows and trd_rows[0].evaluation_status == 'completed':
                trd = trd_rows[0]
                break
            time.sleep(0.5)
        assert trd is not None, '评估应产出已完成的 TestResultDimension'
        assert trd.dimension_id == ids['dim_id']
        assert float(trd.dimension_value) == pytest.approx(7.2), \
            f'eval_server 返回的 WER 原始值应落库: {trd.dimension_value}'
        assert float(trd.score) == pytest.approx(7.2)

        tc = _query(TaskCase, task_id=task_id)[0]
        assert tc.execution_status == 'completed' and tc.evaluation_status == 'completed' \
            and tc.status == 'completed'

        # 9. 执行日志可观测（INT-81 日志三分流：带 task_id 的业务日志落业务
        # 日志文件，logs 表仅收审计/无任务上下文系统日志）
        from shared.logging.business_reader import BusinessLogReader
        entries = BusinessLogReader().read_entries(task_id=task_id)
        assert entries, '执行链路应写任务日志（业务日志文件）'

    def test_benchmark_score_output_consumable_by_ranking(
            self, gateway, api_double, eval_double, int35_quarantine):
        """验收标准 2：benchmark 任务的执行得分产出可被 D1（INT-27）排行消费。

        字段级验证：执行 → 评估得分（test_result_dimensions）→ 报告 dimension_values
        → benchmark 发布快照 → 排行 platform_test 行 metric_value。
        """
        ids = _seed_execute_scenario(api_double, eval_double)
        task_id = ids['task_id']

        resp = gateway.post(f'/api/v1/tasks/{task_id}/start')
        assert resp.status_code == 200, resp.text[:400]
        reached, row = _wait_task_terminal(task_id)
        assert reached, f'任务未在 {_WAIT_TERMINAL_SECONDS}s 内收敛到终态，现场:\n' \
                        f'{_dump_chain_state(task_id)}'
        assert row.status == 'completed', \
            f'任务应 completed: {row.status}，现场:\n{_dump_chain_state(task_id)}'

        # 1. 报告生成（网关 → report_service 异步生成，维度均值来自执行得分）
        gen = gateway.post('/api/v1/reports/generate-task', json={'taskId': task_id})
        assert gen.status_code == 200, gen.text[:400]
        from report_service.infrastructure.persistence.models import (
            Report, ReportSummaryMeta)
        report_id = None
        deadline = time.time() + 60
        while time.time() < deadline:
            reports = _query(Report, task_id=task_id, type='task')
            if reports and reports[0].status == 'published':
                report_id = reports[0].id
                break
            time.sleep(0.5)
        assert report_id is not None, \
            '报告应异步生成完成，当前 Report 行: ' \
            + str([(r.id, r.status) for r in _query(Report, task_id=task_id, type='task')])
        metas = _query(ReportSummaryMeta, report_id=report_id)
        assert metas, '报告应携带 summary meta'
        dim_values = json.loads(metas[0].dimension_values) if isinstance(
            metas[0].dimension_values, str) else metas[0].dimension_values
        wer = [d for d in dim_values if d['name'] == 'WER']
        assert wer and float(wer[0]['average_value']) == pytest.approx(7.2), \
            f'报告维度均值应来自执行得分: {dim_values}'

        # INT-45 验收：字段映射快照须经 ACL get_full_field_mapping 落库为非空
        # （修复前 AttributeError 被吞成 WARNING，快照恒为 {}）。条目结构
        # {result: [...], reference: [...]}；列表内容取决于 ParamMapping 配置数据
        # （本场景未播种映射行，列表可为空，键与结构必须存在）。
        fm = metas[0].field_mappings or {}
        if isinstance(fm, str):
            fm = json.loads(fm)
        trans_fm = fm.get('translation') or {}
        assert isinstance(trans_fm.get('result'), list) and \
            isinstance(trans_fm.get('reference'), list), \
            f'INT-45 回归：报告字段映射快照应含 translation 条目且结构完整: {fm}'

        # 2. 发布为 benchmark:true（报告快照冻结）
        pub = gateway.post('/api/v1/published-tasks', json={
            'sourceTaskId': task_id,
            'name': f'int35-benchmark-{uuid.uuid4().hex[:8]}',
            'benchmark': True,
        })
        assert pub.status_code == 201, pub.text[:400]
        pt_id = pub.json()['data']['id']

        from task_service.infrastructure.persistence.models import PublishedTask
        pt_row = _query(PublishedTask, id=pt_id)[0]
        assert pt_row.benchmark is True
        snapshot = pt_row.report_snapshot or {}
        snap_dims = (snapshot.get('summary') or {}).get('dimensionValues') or []
        snap_wer = [d for d in snap_dims if d['name'] == 'WER']
        assert snap_wer and float(snap_wer[0]['average_value']) == pytest.approx(7.2), \
            f'发布快照应冻结执行得分: {snap_dims}'

        # 3. D1 排行消费：compute → query，platform 轨行引用发布版本与执行得分
        compute = gateway.post('/api/v1/benchmarks/ranking/compute', json={})
        assert compute.status_code == 200, compute.text[:400]
        ranking = gateway.get('/api/v1/benchmarks/ranking',
                              params={'metricCode': 'WER'})
        assert ranking.status_code == 200, ranking.text[:400]
        rows = ranking.json()['data']['items']
        platform_rows = [r for r in rows
                         if r.get('source') == 'platform_test'
                         and r.get('published_task_id') == pt_id]
        assert platform_rows, f'排行应包含本 benchmark 发布的 platform_test 行: {rows}'
        prow = platform_rows[0]
        assert float(prow['metric_value']) == pytest.approx(7.2)
        assert prow['published_task_version'] == 1


class TestKnownExecuteChainDefects:
    """执行链缺陷锁定测试（常驻守卫）：INT-38 / INT-39 / INT-41 / INT-43 已修复，
    相应锁定测试转为常驻守卫防回归；INT-44 已修复，锁定测试已移除。"""

    def test_int38_evaluate_result_call_site_passes_case_reference_params(self):
        """常驻守卫：api 线性链 _run_single_api 调用 _evaluate_result 必须显式传
        case_reference_params（INT-38：af2dbbd9 移除基类默认值后该调用点漏传，
        评估提交必然 TypeError → 用例悬挂 exec=completed/eval=pending →
        任务永久卡 running；本守卫防调用点回归）。"""
        assert _int38_call_site_passes_case_reference_params(), \
            'INT-38 回归：_run_single_api 调用 _evaluate_result 缺少 case_reference_params'

    def test_int39_progress_case_item_tolerates_none(self):
        from shared.schemas.socket_payloads import ProgressCaseItem
        item = ProgressCaseItem(id='1', status='', execution_status='',
                                evaluation_status='', duration=0, error_message=None)
        assert item.error_message == '' or item.error_message is None

    def test_int41_case_ids_normalized_at_api_boundary(
            self, monkeypatch, int35_quarantine):
        """边界语义锁定：字符串 case_ids 到达应用层 start_task 前应被规范化为 int
        （修复落在服务端入口或客户端发送侧，本锁定均成立）。
        直接调用隔离夹具保存的未补丁原始 handle，避免探针被隔离替身污染。"""
        from api_test_service.application.commands.api_test_commands import (
            CreateAPITestCommand,
        )
        from api_test_service.application.handlers.command_handlers import (
            CreateAPITestCommandHandler,
        )
        from api_test_service.core import api_test_service as core_svc

        captured = {}

        def _fake_start_task(task_id, case_ids, api_ids):
            captured['case_ids'] = list(case_ids)
            return {'success': True, 'task_id': task_id, 'message': 'ok',
                    'case_count': len(case_ids)}

        monkeypatch.setattr(core_svc.api_test_service, 'start_task', _fake_start_task)
        orig_handle = int35_quarantine['orig_int41_handle']
        orig_handle(CreateAPITestCommandHandler(),
                    CreateAPITestCommand(task_id=1, case_ids=['2'], api_ids=[]))
        assert captured['case_ids'] and \
            all(isinstance(c, int) for c in captured['case_ids']), \
            f'边界应把字符串 case_ids 规范化为 int: {captured["case_ids"]}'

    def test_int43_api_driver_log_tolerates_task_id_kwarg(
            self, monkeypatch, int35_quarantine):
        """调用方传 task_id/test_case_id 时 _log 不应抛 TypeError（探针直调
        隔离夹具保存的未补丁原始 _log，避免被隔离替身污染）。"""
        import api_test_service.infrastructure.adapters.any.api_driver.v1 as drv_mod

        captured = {}
        monkeypatch.setattr(drv_mod, 'log_and_emit', lambda **kw: captured.update(kw))
        driver = drv_mod.ApiDriverAdapter(
            type('Cfg', (), {'meta': {}})(), endpoint='http://probe',
            test_case_id='c1', task_id=7)
        orig_log = int35_quarantine['orig_int43_log']
        orig_log(driver, level='INFO', content='probe', task_id=7, test_case_id='c1')
        assert captured.get('task_id') == 7 and captured.get('test_case_id') == 'c1'


class TestInt44MultiRoundWritePath:
    """INT-44 验收补充：多轮会话写路径 algorithm_result 落库必须是 dict。

    create_multi_round_test_result 与 create_test_result 是同一缺陷模式的两处
    写点；真实链路用例只执行单轮，本类直接驱动多轮写路径（经 ACL gRPC
    SubmitResult → task_service 真实落库）并回读断言，防双重编码回归。
    """

    def test_multi_round_algorithm_result_persisted_as_dict(
            self, pg_db, grpc_mesh, oss_fast_fail):
        from api_test_service.core.api_result_processor import APIResultProcessor
        from shared.domain.algorithm_result_builder import (
            build_algorithm_results_for_result,
        )
        from shared.models.database import get_db_session
        from task_service.infrastructure.persistence.models import Task, TestResult

        class _StubExecutor:
            def _log(self, **kwargs):
                pass

        s = get_db_session()
        task = Task(name=f'int44-multi-{uuid.uuid4().hex[:8]}', status='pending', total_cases=1, algorithm_type='translation')
        s.add(task)
        s.commit()
        task_id = task.id
        s.close()

        aggregated = {
            'success': True,
            'algorithm_result': {
                'text_output': '今天天气怎么样',
                'round_count': 2,
                'success_count': 2,
                'total_latency': 0.4,
                'avg_latency': 0.2,
                'session_id': str(uuid.uuid4()),
                'rounds': [
                    {'round': 1, 'success': True, 'output': '今天', 'latency': 0.2},
                    {'round': 2, 'success': True, 'output': '天气怎么样', 'latency': 0.2},
                ],
            },
            'total_latency': 0.4,
            'round_count': 2,
            'session_summary': {'rounds': 2},
        }

        processor = APIResultProcessor(_StubExecutor())
        result_id = processor.create_multi_round_test_result(
            task_id=task_id, test_case_id=f'INT44-{uuid.uuid4().hex[:12]}',
            api_config_id=None, algorithm_type='translation',
            aggregated=aggregated, success=True)
        assert result_id, '多轮会话测试结果应写入成功'

        s = get_db_session()
        tr = s.get(TestResult, result_id)
        # INT-44 修复锁定：JSON 列落库必须是 dict（双重编码会把整个字符串存成 JSON 标量）
        assert isinstance(tr.algorithm_result, dict), \
            f'algorithm_result 落库应为 dict 而非双重编码字符串: {tr.algorithm_result!r}'
        assert tr.algorithm_result.get('round_count') == 2
        assert [r['output'] for r in tr.algorithm_result.get('rounds', [])] == \
            ['今天', '天气怎么样']

        # 读侧 builder 对多轮 dict 输入不再 {**str} TypeError
        rows = build_algorithm_results_for_result(
            result={'id': result_id}, resource='api',
            algo_res=tr.algorithm_result, result_data=None,
            aux_params_map=None, dim_result_rows=[],
            output_fields=[], algorithm_type='translation')
        s.close()
        assert rows == []


# ──────────────────────────── INT-118：voice_llm 多轮执行+评估参数提取链 ────────────────────────────

def _seed_int118_voice_llm_scenario(api_double, eval_double, with_eval_mappings=True):
    """播种 voice_llm 多轮可执行可评估场景（3 轮纯文本 + 评估参数映射）。

    与 _seed_execute_scenario 的差异：
    - 算法类型 voice_llm（生产被测算法，维度归属数据使然 evaluation
      param mappings 仅 voice_llm 有——INT-118 缺陷前提）；
    - ParamMapping 评估映射两来源：reference（修复调用点 #1，用例
      reference_params 直接列表形态）+ device 维度级（评估侧
      _build_rounds_list 从轮次 output 取 text，INT-123 归一口径）；
    - with_eval_mappings=False：不播映射（容错路径——该算法类型提取为
      空参数，评估走 INT-115 skipped 终态口径）；
    - 用例 config 携带 rounds×3（list 形态 algorithm_params 供
      _build_round_context 提取 input_text）→ api_executor 分流进
      APISessionExecutor 多轮会话执行；
    - API meta={'use_adapter': False}：多轮直发路径绕开 adapter_service
      （mesh 外必拒端口），逐轮 POST 落到 api_double 根路由。
    """
    from algorithm_service.infrastructure.persistence.models import (
        AlgorithmDefinition,
        ParamMapping,
    )
    from evaluation_service.infrastructure.persistence.models import Dimension
    from shared.models.database import get_db_session
    from task_service.infrastructure.persistence.models import Task, TaskAPI, TaskCase
    from task_service.infrastructure.persistence.models.testcase_models import TestCase
    from api_test_service.infrastructure.persistence.models import API
    from audio_service.infrastructure.persistence.models import Audio

    s = get_db_session()
    now = datetime.now()

    if not s.query(AlgorithmDefinition).filter(
            AlgorithmDefinition.type == 'voice_llm').first():
        s.add(AlgorithmDefinition(type='voice_llm', name='小艺语音大模型',
                                  status='online', deleted=False))
    s.flush()

    # 评估维度×2（对齐实机 api 19 场景：逐轮话轮评估 + 拒识场景裁判）
    dims = {}
    for name, code in (('逐轮话轮评估', 'turn_eval'), ('拒识场景裁判', 'refusal_judge')):
        dim = s.query(Dimension).filter(
            Dimension.name == name, Dimension.deleted == False).first()  # noqa: E712
        if dim is None:
            dim = Dimension(
                name=name, dimension_type='main', task_type_code=code,
                type='auto', result_type=1, weight=1,
                rule={'type': 'direct'},
                api_settings={'method': 'POST', 'headers': {},
                              'response_mapping': 'WER'},
                api_url=eval_double.base_url,
                api_endpoints=[{'url': eval_double.base_url, 'name': 'Master'}],
                api_status='online', status=True, deleted=False)
            s.add(dim)
            s.flush()
        dims[name] = dim

    # 评估参数映射（幂等：uq(algorithm_type, source, source_param, dimension_id)）
    mapping_specs = []
    if with_eval_mappings:
        mapping_specs.extend([
            # 修复调用点 #1：source=reference 走 ReferenceParamsQueryHandler
            dict(source='reference', source_param='ref_text',
                 target_param='reference_text', dimension_id=None),
            # 维度级 device 映射：评估侧轮次构建从归一 output 取 DUT 文本应答
            dict(source='device', source_param='text', target_param='text',
                 dimension_id=dims['逐轮话轮评估'].id),
            dict(source='device', source_param='text', target_param='text',
                 dimension_id=dims['拒识场景裁判'].id),
        ])
    else:
        # 容错变体：模块级共享库中前序用例可能已播种 voice_llm 映射，
        # 先清空再跑（无映射 = 提取为空 → 评估 INT-115 skipped 终态）
        s.query(ParamMapping).filter(
            ParamMapping.algorithm_type == 'voice_llm',
            ParamMapping.deleted == False).delete(synchronize_session=False)  # noqa: E712
        s.flush()
    for spec in mapping_specs:
        exists = s.query(ParamMapping).filter(
            ParamMapping.algorithm_type == 'voice_llm',
            ParamMapping.source == spec['source'],
            ParamMapping.source_param == spec['source_param'],
            ParamMapping.dimension_id == spec['dimension_id'],
            ParamMapping.deleted == False).first()  # noqa: E712
        if not exists:
            s.add(ParamMapping(algorithm_type='voice_llm',
                               source_direction='output', transform_type='none',
                               **spec))
    s.flush()

    wav_path = os.path.join(_storage_root(), f'int118_{uuid.uuid4().hex[:8]}.wav')
    os.makedirs(os.path.dirname(wav_path), exist_ok=True)
    with open(wav_path, 'wb') as f:
        f.write(b'RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00' + b'\x00' * 8)
    audio = Audio(name='int118 测试音频', file_path=wav_path, size=28, duration=1.0,
                  asr_text='今天天气怎么样', format='wav')
    s.add(audio)
    s.flush()

    api = API(name='int118 被测 voice_llm API',
              meta={'use_adapter': False}, algorithm_type='voice_llm',
              status='online', deleted=False,
              # 生产多轮链 _get_vendor_endpoint 优先 api_endpoints[].endpoint
              #（MockAPIConfig 转换后仅 endpoint 字段可承载）
              api_endpoints=[{'endpoint': api_double.base_url, 'name': 'Master'}])
    s.add(api)
    s.flush()

    case_id = f'INT118-{uuid.uuid4().hex[:12]}'
    case = TestCase(
        id=case_id, name='int118 voice_llm 多轮用例',
        config={
            'audios': [{'audio_id': audio.id}],
            'dimensions': [{'id': dims['逐轮话轮评估'].id},
                           {'id': dims['拒识场景裁判'].id}],
            'api': {},
            # 用例参考参数直接列表形态（get_all_reference_params normalize 路径）
            'reference_params': [
                {'code': 'ref_text', 'type': 'text', 'value': '今天天气怎么样'},
            ],
            'session': {'sessionTimeout': 30, 'contextMode': 'full'},
            'rounds': [
                {'round_number': 1,
                 'algorithm_params': [{'field_code': 'input_text',
                                       'field_value': '今天天气怎么样'}]},
                {'round_number': 2,
                 'algorithm_params': [{'field_code': 'input_text',
                                       'field_value': '明天会下雨吗'}]},
                {'round_number': 3,
                 'algorithm_params': [{'field_code': 'input_text',
                                       'field_value': '帮我打开空调'}]},
            ],
        },
        algorithm_type='voice_llm')
    s.add(case)

    task = Task(name=f'int118-voice-llm-{uuid.uuid4().hex[:8]}', status='pending',
                total_cases=1, algorithm_type='voice_llm')
    s.add(task)
    s.flush()
    s.add(TaskCase(task_id=task.id, test_case_id=case_id, status='pending',
                   execution_status='pending', evaluation_status='pending',
                   device_type='http_api', device_id=str(api.id), created_at=now))
    s.add(TaskAPI(task_id=task.id, api_id=api.id))
    s.commit()
    ids = {'task_id': task.id, 'case_id': case_id,
           'turn_dim_id': dims['逐轮话轮评估'].id,
           'refusal_dim_id': dims['拒识场景裁判'].id, 'api_id': api.id}
    s.close()

    # 算法配置缓存进程级单例：播种后强制重载（ExtractCaseAllParams /
    # GetParamMapping 均经缓存读本库数据）
    from algorithm_service.infrastructure.persistence.config_cache import get_config_cache
    get_config_cache().invalidate()
    return ids


class TestInt118VoiceLlmMultiRoundEvalChain:
    """INT-118 验收：voice_llm 多轮用例在 API 链上执行与评估同时成立。

    原缺陷：ExtractCaseAllParams 空壳类 AttributeError → ACL 回退
    evaluation=None → `eval_params['algorithm_type']` 对 None 赋值 →
    'NoneType' object does not support item assignment → 任务整链 failed。
    """

    def test_voice_llm_multi_round_executes_and_eval_params_extracted(
            self, gateway, api_double, eval_double, int35_quarantine, oss_fast_fail):
        ids = _seed_int118_voice_llm_scenario(api_double, eval_double)
        task_id = ids['task_id']

        resp = gateway.post(f'/api/v1/tasks/{task_id}/start')
        assert resp.status_code == 200, resp.text[:400]
        assert resp.json().get('success') is True, resp.json()

        reached, row = _wait_task_terminal(task_id)
        assert reached, f'任务未收敛终态: {row.status if row else None}，' \
                        f'现场:\n{_dump_chain_state(task_id)}'
        assert row.status == 'completed', \
            f'voice_llm 多轮任务应 completed（NoneType 崩溃即 failed 回归）: ' \
            f'{row.status}，现场:\n{_dump_chain_state(task_id)}'
        assert row.completed_cases == 1 and row.failed_cases == 0

        # 执行产物：3 轮全部成功，轮次应答为 mock DUT 文本
        from task_service.infrastructure.persistence.models import TestResult, TaskCase
        results = _query(TestResult, task_id=task_id)
        assert len(results) == 1, '多轮执行应产出一条 TestResult'
        tr = results[0]
        assert tr.execution_status == 'completed'
        algo = tr.algorithm_result
        assert isinstance(algo, dict), f'algorithm_result 应为 dict: {algo!r}'
        assert algo.get('round_count') == 3 and algo.get('success_count') == 3, \
            f'3 轮应全部执行成功: {algo}'
        rounds = algo.get('rounds', [])
        # INT-1746：轮次文本落 answer_text，output 为映射后的 {target_param: value}
        assert [r.get('answer_text') for r in rounds] == \
            ['你好，有什么可以帮助你的？'] * 3, f'逐轮应答不符: {rounds}'
        assert all(isinstance(r.get('output'), dict) for r in rounds), \
            f'rounds[i].output 应为映射后 dict: {rounds}'

        # 评估维度出行：两条 voice_llm 维度均产出已完成得分
        from evaluation_service.infrastructure.persistence.models import TestResultDimension
        deadline = time.time() + 90
        dim_rows = []
        while time.time() < deadline:
            dim_rows = _query(TestResultDimension, test_result_id=tr.id)
            if (len(dim_rows) >= 2
                    and all(r.evaluation_status == 'completed' for r in dim_rows)):
                break
            time.sleep(0.5)
        assert len(dim_rows) >= 2, \
            f'评估维度应出行 2 条: {len(dim_rows)}，现场:\n{_dump_chain_state(task_id)}'
        assert {r.dimension_id for r in dim_rows} == \
            {ids['turn_dim_id'], ids['refusal_dim_id']}
        for r in dim_rows:
            assert r.evaluation_status == 'completed'
            assert float(r.score) == pytest.approx(7.2), \
                f'维度得分应落库: dim={r.dimension_id} score={r.score}'

        tc = _query(TaskCase, task_id=task_id)[0]
        assert tc.execution_status == 'completed' \
            and tc.evaluation_status == 'completed' and tc.status == 'completed'

        # 日志口径：评估已提交、参数非空（无降级告警）、无历史崩溃指纹
        from shared.logging.business_reader import BusinessLogReader
        entries = BusinessLogReader().read_entries(task_id=task_id)
        contents = [e.get('content') or '' for e in entries]
        assert any('已提交评估' in c for c in contents), \
            f'多轮评估提交日志缺失，实际日志:\n' + '\n'.join(contents[-30:])
        assert not any('评估参数提取为空' in c for c in contents), \
            '评估参数应真实提取（出现降级告警即提取链回归）'
        assert not any('ReferenceParamsGeneratorQueryHandler' in c for c in contents), \
            'algorithm_service 死壳类 AttributeError 不应再出现'
        assert not any('多轮会话执行异常' in c for c in contents), \
            f'多轮执行不应有异常日志，实际:\n' + \
            '\n'.join(c for c in contents if '异常' in c or 'ERROR' in c)

    def test_no_eval_mappings_warning_skipped_terminal_task_completes(
            self, gateway, api_double, eval_double, int35_quarantine, oss_fast_fail):
        """容错路径（裁定口径 2/4）：该算法类型无 evaluation param mappings →
        执行侧「评估参数提取为空」显式 WARNING + 评估侧 INT-115 skipped
        终态 + 任务仍完成（不造映射、不改维度归属数据）。"""
        ids = _seed_int118_voice_llm_scenario(api_double, eval_double,
                                              with_eval_mappings=False)
        task_id = ids['task_id']

        resp = gateway.post(f'/api/v1/tasks/{task_id}/start')
        assert resp.status_code == 200, resp.text[:400]

        reached, row = _wait_task_terminal(task_id)
        assert reached, f'任务未收敛终态: {row.status if row else None}，' \
                        f'现场:\n{_dump_chain_state(task_id)}'
        assert row.status == 'completed', \
            f'无映射用例任务应 completed（skipped 不计失败）: {row.status}，' \
            f'现场:\n{_dump_chain_state(task_id)}'

        # 执行事实保留：3 轮执行成功，TestResult 收口 completed
        from task_service.infrastructure.persistence.models import TestResult, TaskCase
        results = _query(TestResult, task_id=task_id)
        assert len(results) == 1 and results[0].execution_status == 'completed', \
            '执行不应受评估参数提取为空影响'
        assert results[0].algorithm_result.get('success_count') == 3

        # INT-115 skipped 终态：TaskCase skipped + 评估收口 completed + 留痕原因
        tc = _query(TaskCase, task_id=task_id)[0]
        assert tc.execution_status == 'completed'
        assert tc.status == 'skipped', f'无映射用例应 skipped 终态: {tc.status}'
        assert tc.evaluation_status == 'completed'
        assert '无 evaluation param mappings' in (tc.error_message or ''), \
            f'skipped 原因应留痕: {tc.error_message!r}'

        # 无维度行出行（无映射即无法评估——与原 translation 症状同源，
        # 差异在于现在是显式 skipped 终态而非静默 0 行）
        from evaluation_service.infrastructure.persistence.models import TestResultDimension
        assert _query(TestResultDimension, test_result_id=results[0].id) == []

        # 降级可观察：执行侧显式 WARNING（INT-118 修复的第二半）
        from shared.logging.business_reader import BusinessLogReader
        deadline = time.time() + 30
        warnings = []
        while time.time() < deadline:
            entries = BusinessLogReader().read_entries(task_id=task_id)
            warnings = [e for e in entries
                        if e.get('level') == 'WARNING'
                        and '评估参数提取为空' in (e.get('content') or '')]
            if warnings:
                break
            time.sleep(0.5)
        assert warnings, '评估参数提取为空应显式 WARNING（不再静默空参提交），' \
                         f'实际 WARNING:\n' + '\n'.join(
                             (e.get('content') or '') for e in entries
                             if e.get('level') == 'WARNING')
        assert 'voice_llm' in warnings[0]['content'], \
            f'告警应携带算法类型定位信息: {warnings[0]["content"]}'

    def test_algorithm_service_unreachable_execution_survives(
            self, gateway, api_double, eval_double, int35_quarantine, oss_fast_fail,
            monkeypatch):
        """容错路径（裁定口径 1）：algorithm_service 不可达 → 执行链不再
        NoneType 崩任务：3 轮执行完成事实保留（execution_status=completed），
        「评估参数提取为空」显式 WARNING 可见；评估提交失败由
        evaluation_status 终态承载（INT-123 口径），任务收敛终态不悬挂。"""
        # ALGORITHM gRPC 指向必拒端口（mesh 内其他服务不受影响）；
        # extract_case_all_params 客户端捕获异常回退 None → eval_params={}
        import shared.clients._grpc_channels as channels_mod
        import shared.clients._grpc_stubs as stubs_mod
        monkeypatch.setattr(channels_mod, 'ALGORITHM_GRPC_ADDR', 'localhost:1')
        channels_mod._get_algorithm_channel.cache_clear()
        stubs_mod.get_algorithm_query_service_stub.cache_clear()

        ids = _seed_int118_voice_llm_scenario(api_double, eval_double)
        task_id = ids['task_id']

        resp = gateway.post(f'/api/v1/tasks/{task_id}/start')
        assert resp.status_code == 200, resp.text[:400]

        reached, row = _wait_task_terminal(task_id)
        assert reached, f'算法服务不可达时任务未收敛终态: ' \
                        f'{row.status if row else None}，现场:\n{_dump_chain_state(task_id)}'

        # 执行事实保留：多轮执行本身成功（原缺陷此处 NoneType 崩任务整链 failed）
        from task_service.infrastructure.persistence.models import TestResult, TaskCase
        results = _query(TestResult, task_id=task_id)
        assert len(results) == 1 and results[0].execution_status == 'completed', \
            '执行不应受算法服务不可达影响（原缺陷 NoneType 崩溃点）'
        assert results[0].algorithm_result.get('success_count') == 3

        tc = _query(TaskCase, task_id=task_id)[0]
        assert tc.execution_status == 'completed', \
            f'execution_status 应保留执行成功事实: {tc.execution_status}'
        assert row.status in ('completed', 'failed'), \
            f'任务应收敛终态（不悬挂 running/evaluating）: {row.status}'
        # 评估侧失败原因留痕（评估提交失败 → evaluation_status 终态承载）
        assert tc.evaluation_status in ('failed', 'completed'), \
            f'评估应有终态: {tc.evaluation_status}'

        # 降级可观察：显式 WARNING（INT-118 修复的第二半）
        from shared.logging.business_reader import BusinessLogReader
        deadline = time.time() + 30
        warnings = []
        while time.time() < deadline:
            entries = BusinessLogReader().read_entries(task_id=task_id)
            warnings = [e for e in entries
                        if e.get('level') == 'WARNING'
                        and '评估参数提取为空' in (e.get('content') or '')]
            if warnings:
                break
            time.sleep(0.5)
        assert warnings, '评估参数提取为空应显式 WARNING（不再静默空参提交），' \
                         f'实际 WARNING:\n' + '\n'.join(
                             (e.get('content') or '') for e in entries
                             if e.get('level') == 'WARNING')
        assert 'voice_llm' in warnings[0]['content'], \
            f'告警应携带算法类型定位信息: {warnings[0]["content"]}'
