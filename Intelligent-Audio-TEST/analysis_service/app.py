# -*- coding: utf-8 -*-
"""analysis_service FastAPI 入口（HTTP 5012）。

职责：订阅执行/评估/任务事件，调用用户模型生成分析结论；对外提供分析查询。
"""
import logging
import os
import sys
from contextlib import asynccontextmanager

current_dir = os.path.dirname(os.path.abspath(__file__))
project_dir = os.path.dirname(current_dir)
sys.path.insert(0, project_dir)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(project_dir, '.env'))
except ImportError:
    pass

from fastapi import FastAPI  # noqa: E402

from analysis_service.config.config import Config  # noqa: E402
from analysis_service.interfaces.api.internal_routes import (  # noqa: E402
    router as internal_router,
)
from analysis_service.interfaces.api.routes import router as analysis_router  # noqa: E402
from shared.models.database import init_db  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(name)s: %(message)s')

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Config.validate()
    init_db(pool_size=Config.DB_POOL_SIZE)
    # 导入 PO 注册到 Base.metadata（查询/写入均依赖）
    from analysis_service.infrastructure.persistence.models import AnalysisRecord  # noqa: F401

    from analysis_service.application.services.analysis_orchestrator import (
        AnalysisOrchestrator,
    )
    from analysis_service.application.services.analysis_runner import AnalysisRunner
    from analysis_service.infrastructure.context_source import task_context_source
    from analysis_service.infrastructure.persistence.analysis_repository import (
        analysis_repository,
    )
    from analysis_service.infrastructure.skill_loader import SkillLoader

    skills = SkillLoader(Config.SKILLS_ROOT, Config.SKILL_CACHE_TTL_SECONDS)
    runner = AnalysisRunner(repository=analysis_repository, skills=skills,
                            context=task_context_source)
    app.state.runner = runner

    orchestrator = None
    if Config.ENABLED:
        orchestrator = AnalysisOrchestrator(runner=runner,
                                            context=task_context_source)
        orchestrator.start()
    else:
        logger.info('ANALYSIS_ENABLED=false：不启动事件订阅')
    app.state.orchestrator = orchestrator

    logger.info('analysis_service 启动完成 port=%s skills_root=%s',
                Config.PORT, Config.SKILLS_ROOT)
    yield

    if orchestrator is not None:
        orchestrator.stop()


def create_app() -> FastAPI:
    app = FastAPI(title='analysis_service', lifespan=lifespan)

    @app.get('/health')
    def health():
        return {
            'status': 'ok',
            'service': Config.SERVICE_NAME,
            'enabled': bool(Config.ENABLED),
        }

    app.include_router(analysis_router, prefix='/api/v1/analysis',
                       tags=['analysis'])
    # 报告灵犀分析（report_service 内部调用；X-Internal-Token 校验）
    app.include_router(internal_router, prefix='/internal/analysis',
                       tags=['internal'])
    return app


app = create_app()


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(
        'analysis_service.app:app',
        host='0.0.0.0',
        port=Config.PORT,
        workers=1,
        log_level='info',
    )
