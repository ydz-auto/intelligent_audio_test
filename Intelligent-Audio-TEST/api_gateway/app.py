"""
API Gateway 服务启动入口 —— FastAPI + DDD 版
职责：HTTP 路由、WebSocket 日志推送、SSE 事件流、服务注册
"""
import os
import sys
import logging
from contextlib import asynccontextmanager

# 确保能找到 shared 包
current_dir = os.path.dirname(os.path.abspath(__file__))
project_dir = os.path.dirname(current_dir)
sys.path.insert(0, project_dir)

# 加载 .env 环境变量
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(project_dir, '.env'))
except ImportError:
    logging.getLogger(__name__).debug("python-dotenv 未安装，跳过 .env 加载")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from shared.models.database import init_db
from shared.utils.service_registry import RedisServiceRegistry
from api_gateway.config.config import Config

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时初始化，关闭时清理"""
    Config.validate()
    # INT-406：AUTH_MODE=off 显式守卫——启动即打显式横幅（对偶前端 INT-181）
    from shared.constants.auth_mode import log_auth_mode_banner
    log_auth_mode_banner(logger, Config.AUTH_MODE)
    init_db(pool_size=3)
    app.state.audio_storage_path = Config.AUDIO_STORAGE_PATH

    # 初始化 Socket.IO 管理器（UC-1001：日志统一经 EventBus 转发，
    # 不再注入 log_handler 直发回调 set_ws_broadcast_callback）
    from api_gateway.websocket.socketio_server import ws_manager
    from shared.utils.log_handler import set_socketio, get_db_handler
    set_socketio(ws_manager)

    # 将 DatabaseLogHandler 挂到 root logger，使标准 logging.getLogger() 调用也走分流逻辑
    root_logger = logging.getLogger()
    root_logger.addHandler(get_db_handler())
    root_logger.setLevel(logging.INFO)

    # 保存主线程事件循环，供后台线程的事件转发使用
    import asyncio as _asyncio
    try:
        ws_manager._main_loop = _asyncio.get_running_loop()
    except RuntimeError as e:
        logger.debug("获取运行中事件循环失败: %s", e)

    # 服务注册
    registry = RedisServiceRegistry()
    registry.register('api_gateway', Config.SERVICE_HOST, Config.PORT)

    # 启动 EventBus 五通道转发线程：订阅 TASK/CASE/DEVICE/REPORT/CONFIG 事件，
    # 把面向前端的实时事件（task_log/task_progress/import_progress/报告生成）转发给 Socket.IO
    from api_gateway.infrastructure.event_bus_forwarder import start_event_forwarder
    start_event_forwarder(ws_manager)

    # INT-2312：用例导出异步作业——接管遗留作业（running→failed / queued 重投）
    # 并起产物 TTL 清理线程。Redis / 存储不可用不阻断网关启动（提交接口自会 503）。
    job_manager = None
    try:
        from api_gateway.application.services.testcase.testcase_export_job import (
            get_export_job_manager,
        )
        job_manager = get_export_job_manager()
        job_manager.start_maintenance()
    except Exception:
        logger.warning("用例导出作业维护线程启动失败（不影响其余功能）", exc_info=True)

    # 软删除硬清理已下沉至各微服务（各自只清理 owned 表），api_gateway 不再负责
    logger.info("API Gateway (FastAPI + DDD) started on port %s", Config.PORT)
    yield
    logger.info("API Gateway shutting down")
    if job_manager is not None:
        try:
            job_manager.shutdown()
        except Exception:
            logger.warning("用例导出作业收尾失败", exc_info=True)


def _configure_cors(app: FastAPI) -> None:
    """SEC-09：CORS 仅按显式白名单放行；默认关闭（前端同源代理），
    禁止 allow_origins=["*"] + allow_credentials=True 反射任意 Origin。"""
    cors_origins = list(getattr(Config, 'CORS_ALLOW_ORIGINS', ()) or ())
    if not cors_origins:
        return
    wildcard = '*' in cors_origins
    if wildcard:
        logger.warning(
            'CORS_ALLOW_ORIGINS 含 *：已禁用 allow_credentials（不安全组合）')
        cors_origins = ['*']
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=not wildcard,
        allow_methods=['*'],
        allow_headers=['*'],
    )


def create_app(config_name='default') -> FastAPI:
    app = FastAPI(
        title="Intelligent Audio Test - API Gateway (DDD)",
        lifespan=lifespan,
    )

    _configure_cors(app)

    # INT-233：统一异常处理器——service 层 model_validate（查询参数/请求体）
    # 抛出的 ValidationError 统一转 422 结构化错误，不再以 500 裸错误漏出
    from api_gateway.utils.error_handlers import register_error_handlers
    register_error_handlers(app)

    # 注册 request_adapter 中间件（将 FastAPI 请求注入 ContextVar）
    from api_gateway.middleware import (
        RequestAdapterMiddleware,
        AuthMiddleware,
        AuthModeHeaderMiddleware,
        SecurityHeadersMiddleware,
    )
    from shared.utils.naming_middleware import NamingAliasMiddleware
    app.add_middleware(RequestAdapterMiddleware)
    app.add_middleware(AuthMiddleware, auth_mode=Config.AUTH_MODE)
    # INT-406：认证模式提示头（包在 AuthMiddleware 外层，401 短接响应也带）
    app.add_middleware(AuthModeHeaderMiddleware, auth_mode=Config.AUTH_MODE)
    app.add_middleware(NamingAliasMiddleware)

    # 请求级 DB session scope（INT-90 缺陷 A）：请求结束归还连接池，
    # 毒化不跨请求存活。最后添加 = 包在最外层，覆盖全部内部中间件与路由。
    from shared.infrastructure.db_session_middleware import DbSessionScopeMiddleware
    app.add_middleware(DbSessionScopeMiddleware)

    # INT-1276：响应压缩在网关侧统一开（前端 nginx 只压静态产物，/api/ 代理不重复压）。
    # Starlette 的 GZipMiddleware 自带排除表：text/event-stream（SSE 事件流）、
    # audio/*（音频下载）、图片/字体等已排除，不会被缓冲或二次压缩。
    # 放在最后添加 = 包在最外层，401 短接与异常响应也能带上 Content-Encoding。
    from fastapi.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)
    # SEC-10：安全响应头包在最外层，401 短接/异常/流式响应也能带上
    app.add_middleware(SecurityHeadersMiddleware)

    # 通用接口限流（令牌桶）：挂最外层，超限请求在鉴权/DB/压缩前直接 429 +
    # Retry-After；阈值与豁免路径见 api_gateway/config/config.py 的 RATE_LIMIT_*。
    from api_gateway.rate_limit import RateLimitMiddleware
    app.add_middleware(RateLimitMiddleware)

    # 注册 API 路由
    from api_gateway.routes.auth_bp import router as auth_router
    from api_gateway.routes.testcase_bp import router as testcase_router
    from api_gateway.routes.group_bp import router as group_router
    from api_gateway.routes.device_bp import router as device_router
    from api_gateway.routes.playback_bp import router as playback_router
    from api_gateway.routes.laboratory_bp import router as laboratory_router
    from api_gateway.routes.report_bp import router as report_router
    from api_gateway.routes.report_studio_bp import router as report_studio_router
    from api_gateway.routes.task_bp import router as task_router
    from api_gateway.routes.cherry_pick_bp import router as cherry_pick_router
    from api_gateway.routes.review_bp import router as review_router
    from api_gateway.routes.analysis_bp import router as analysis_router
    from api_gateway.routes.published_task_bp import router as published_task_router
    from api_gateway.routes.api_bp import router as api_router
    from api_gateway.routes.execution_bp import router as execution_router
    from api_gateway.routes.audio_bp import router as audio_router
    from api_gateway.routes.evaluation_bp import router as evaluation_router
    from api_gateway.routes.log_bp import router as log_router
    from api_gateway.routes.spl_bp import router as spl_router
    from api_gateway.routes.digital_spl_bp import router as digital_spl_router
    from api_gateway.routes.algorithm_bp import router as algorithm_router
    from api_gateway.routes.tag_bp import router as tag_router
    from api_gateway.routes.evaluation_strategy_bp import router as evaluation_strategy_router
    from api_gateway.routes.home_bp import router as home_router
    from api_gateway.routes.sse_bp import router as sse_router
    from api_gateway.routes.data_transfer_bp import router as data_transfer_router
    from api_gateway.routes.benchmark_bp import router as benchmark_router
    from api_gateway.routes.user_bp import router as user_router
    from api_gateway.routes.role_bp import router as role_router
    from api_gateway.routes.oauth_bp import router as oauth_router
    # INT-620：站点状态 / 系统选项 KV（对位 newAPI /api/status、/api/option/，
    # 根级挂载无 /api/v1 前缀；权限码 status:read / option:read|write）
    from api_gateway.routes.status_bp import router as status_router
    from api_gateway.routes.option_bp import router as option_router
    from api_gateway.routes.internal_config_bp import router as internal_config_router
    # INT-1150：skill 包下载（/api/v1/agent/skill）+ MCP 适配端点（/api/v1/mcp）
    from api_gateway.routes.agent_bp import router as agent_router, mcp_router

    app.include_router(auth_router, prefix='/api/v1/auth', tags=['auth'])
    # 服务间运行时评估配置（X-Internal-Token 校验，供 eval_server/evaluation_service 拉取）
    app.include_router(internal_config_router, prefix='/api', tags=['internal'])
    app.include_router(user_router, prefix='/api/v1/auth', tags=['auth-management'])
    app.include_router(role_router, prefix='/api/v1/auth', tags=['auth-management'])
    app.include_router(oauth_router, prefix='/api/v1/auth', tags=['oauth-management'])
    app.include_router(testcase_router, prefix='/api/v1/testcases', tags=['testcases'])
    app.include_router(group_router, prefix='/api/v1/groups', tags=['groups'])
    app.include_router(device_router, prefix='/api/v1/test-devices', tags=['devices'])
    app.include_router(playback_router, prefix='/api/v1/playback-devices', tags=['playback'])
    # INT-655 实验室管理（设备页「更多操作」→「实验室管理」；实验室扩展功能设计.md §5.1）
    app.include_router(laboratory_router, prefix='/api/v1/laboratories', tags=['laboratories'])
    app.include_router(report_router, prefix='/api/v1/reports', tags=['reports'])
    # INT-673：Report Studio 业务资产（documents/versions/charts/exports）
    app.include_router(report_studio_router, prefix='/api/v1/report-studio', tags=['report-studio'])
    app.include_router(task_router, prefix='/api/v1/tasks', tags=['tasks'])
    # INT-339 挑选合并：/tasks/cherry-picks 前缀（设计文档 §8 契约路径）
    app.include_router(cherry_pick_router, prefix='/api/v1/tasks/cherry-picks', tags=['cherry-picks'])
    # INT-340 人工复核：/tasks/results 前缀（复核提交/计数/历史）
    app.include_router(review_router, prefix='/api/v1/tasks/results', tags=['task-review'])
    app.include_router(analysis_router, prefix='/api/v1/analysis', tags=['analysis'])
    app.include_router(published_task_router, prefix='/api/v1/published-tasks', tags=['published-tasks'])
    app.include_router(api_router, prefix='/api/v1/apis', tags=['apis'])
    app.include_router(execution_router, prefix='/api/v1/execution', tags=['execution'])
    app.include_router(audio_router, prefix='/api/v1/audios', tags=['audios'])
    app.include_router(evaluation_router, prefix='/api/v1/evaluation', tags=['evaluation'])
    app.include_router(log_router, prefix='/api/v1/logs', tags=['logs'])
    app.include_router(spl_router, prefix='/api/v1/spl', tags=['spl'])
    app.include_router(digital_spl_router, prefix='/api/v1/digital-spl', tags=['digital-spl'])
    app.include_router(algorithm_router, prefix='/api/v1/algorithm', tags=['algorithm'])
    app.include_router(tag_router, prefix='/api/v1/tags', tags=['tags'])
    # INT-590 评估策略：/evaluation-strategies 前缀（策略归用例域）
    app.include_router(evaluation_strategy_router, prefix='/api/v1/evaluation-strategies', tags=['evaluation-strategies'])
    app.include_router(home_router, prefix='/api/v1/home', tags=['home'])
    app.include_router(sse_router, prefix='/api/v1/sse', tags=['sse'])
    app.include_router(data_transfer_router, prefix='/api/v1/data-transfer', tags=['data-transfer'])
    app.include_router(benchmark_router, prefix='/api/v1/benchmarks', tags=['benchmarks'])

    # INT-620：站点状态 / 系统选项 KV —— 对位 newAPI 根级路径（无 /api/v1 前缀）
    app.include_router(status_router, prefix='/api', tags=['status'])
    app.include_router(option_router, prefix='/api', tags=['option'])

    # INT-1150：skill 包下载 + MCP 适配端点（联接你的 agent；MCP 与 skill
    # 同一 access token 通用，AuthMiddleware 单分支鉴权）
    app.include_router(agent_router, prefix='/api/v1/agent', tags=['agent-skill'])
    app.include_router(mcp_router, prefix='/api/v1/mcp', tags=['mcp'])

    # INT-2451：Agent 运行底座（sessions / runs / events / approvals）代理到
    # agent_service；鉴权/租户/限流/审计仍在网关，代理不绕过 AuthMiddleware
    from api_gateway.routes.agent_runtime_bp import router as agent_runtime_router
    app.include_router(agent_runtime_router, prefix='/api/v1/agent',
                       tags=['agent-runtime'])

    # INT-2549：自定义 Skill（CRUD / 导入导出 / 发布 / fork / 版本），
    # 权限码 agent:skill:read / agent:skill:manage，透明转发到 agent_service
    from api_gateway.routes.agent_skill_bp import router as agent_skill_router
    app.include_router(agent_skill_router, prefix='/api/v1/agent',
                       tags=['agent-skills'])

    # INT-2488：用户模型供应商（provider 管理 / 验证 / 模型目录），
    # 权限码 agent:provider:manage；审计只记 provider_id 与操作类型
    from api_gateway.routes.agent_provider_bp import router as agent_provider_router
    app.include_router(agent_provider_router, prefix='/api/v1/agent',
                       tags=['agent-providers'])

    # INT-766/INT-787：系统健康汇总（网关 + 认证服务），供「关于」页版本与服务状态卡真实接线
    from api_gateway.routes.system_bp import router as system_router
    app.include_router(system_router, prefix='/api/v1/system', tags=['system'])

    # 收藏 / 回收站（INT-141）：favorite/restore/purge 动作路由与 GET /favorites
    from api_gateway.routes.favorite_trash_bp import router as favorite_trash_router
    app.include_router(favorite_trash_router, prefix='/api/v1', tags=['favorites-trash'])

    # 挂载 Socket.IO ASGI 子应用（前端 socket.io-client 连 /socket.io/）
    from api_gateway.websocket.socketio_server import sio_app
    app.mount('/socket.io', sio_app)

    @app.get('/health')
    def health():
        # PLATFORM_VERSION 标记：tests/api 健康检查据此区分 V9.7.31 与同端口
        # 的 V9.7.10 单体版，避免跨版本误连产生假失败
        # database 字段（INT-246）：tests/api 实机门禁据此校验栈已切隔离
        # 测试库，禁止对共享业务库执行写入型验收
        from shared.constants.database import database_name_of
        return {'status': 'ok', 'service': 'api_gateway',
                'version': Config.PLATFORM_VERSION,
                'database': database_name_of(Config.DATABASE_URL)}

    return app


app = create_app()


if __name__ == '__main__':
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(
        "api_gateway.app:app",
        host="0.0.0.0",
        port=Config.PORT,
        workers=1,
        log_level="info",
    )
