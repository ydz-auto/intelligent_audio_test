# Intelligent Audio Test

智能语音算法自动化测试平台，面向语音交互大模型 / 算法的端到端（E2E）与 API 自动化测试，覆盖测试用例管理、音频播放与采集、设备自动化驱动、多维度评估、报告对比全流程。

## 核心特性

- **微服务架构（DDD + CQRS）**：13 个后端微服务（FastAPI + gRPC），按 `interfaces → application → domain → infrastructure` 分层
- **双测试模式**：端到端测试（E2E，真机自动化）与 API 测试（HTTP/SSE/流式接口，多路并发）
- **音频引擎**：多音频并行播放、交叠播放、时间戳对齐、声压级（SPL）校准与映射
- **多设备驱动**：Android（adbutils/uiautomator2）、HarmonyOS（hypium/wda）、环境设备（Modbus/串口）
- **多维度评估**：WER/SER/DER/LLM Judge/小艺/环境音/打断/时延等维度，动态可配置
- **实时通信**：Socket.IO 日志推送 + Redis Pub/Sub 进度广播 + SSE 事件流
- **算法配置化**：动态表单驱动算法接入，零代码新增被测算法
- **RBAC 权限**：基于 Redis 的认证/OAuth（本地与华为云模式）+ 角色权限模型
- **报告对比**：任务级/用例级/标签级多维度对比，时间轴说话人自动匹配，异步生成
- **灵犀 Agent**：Agent 对话 / 工具调用 / 审批流（`agent_service`）+ 事件驱动的 LLM 分析（`analysis_service`）

## 技术栈

### 后端

| 类别 | 技术 |
|------|------|
| Web 框架 | FastAPI + Uvicorn |
| RPC | gRPC + Protocol Buffers |
| 数据库 | PostgreSQL 16 + SQLAlchemy 2.0 |
| 对象存储 | RustFS（S3 兼容，单桶模式 + 前端分片直传） |
| 缓存 / 消息 | Redis（Pub/Sub + 服务发现 + 分布式协调） |
| 认证 | OAuth2 + JWT + RBAC |
| 数据校验 | Pydantic 2.0 |
| 音频处理 | pydub / librosa / soundfile / scipy / pyaudio |
| 设备自动化 | adbutils / uiautomator2 / pymodbus / hypium / wda |

### 前端

| 类别 | 技术 |
|------|------|
| 框架 | React 19 + TypeScript |
| 构建 | Rsbuild（dev server 5273，生产由 `docker/deploy_demo_frontends.ps1` 部署到 15173） |
| 路由 | TanStack Router（文件路由） |
| 数据与状态 | TanStack Query + Zustand |
| 表格 / 图表 | TanStack Table + VChart（@visactor/react-vchart）/ chart.js |
| UI | Base UI（shadcn 风格封装）+ Tailwind CSS 4 + next-themes |
| 测试 | Vitest + Testing Library + jsdom |

前端开发规范详见 [frontend-react/AGENTS.md](frontend-react/AGENTS.md)。

## 架构总览

```
                      ┌────────────────────────────┐
                      │ frontend-react (React 19)  │
                      └────────────┬───────────────┘
                           HTTP / WebSocket / SSE（→ 5000）
                                   ▼
                       ┌───────────────────────┐
                       │    api_gateway :5000   │
                       │ 路由 · WS · SSE · 鉴权 │
                       └───┬────┬────┬────┬────┘
                    gRPC/HTTP│    │    │    │
               ┌─────────────┘    │    │    └─────────────┐
               ▼                  ▼    ▼                  ▼
        ┌──────────────┐  ┌─────────────────┐   ┌──────────────────┐
        │ 业务服务 (HTTP) │  │ 认证/算法服务    │   │ gRPC-only 服务    │
        │ task 5001     │  │ auth 5009       │   │ audio 50052       │
        │ e2e 5002      │  │ algorithm 5007  │   │ device 50053      │
        │ api_test 5003 │  └─────────────────┘   └──────────────────┘
        │ eval 5004     │
        │ report 5006   │
        └──────┬───────┘
               │
        ┌──────┴─────────────────────────────────┐
        │ PostgreSQL 5432 · Redis 6379 · RustFS 9000 │
        └────────────────────────────────────────┘
```

### 微服务清单

端口统一注册在 [shared/config/service_ports.py](shared/config/service_ports.py)，禁止散落硬编码。

| 服务 | HTTP | gRPC | 职责 |
|------|------|------|------|
| api_gateway | 5000 | - | HTTP 路由、WebSocket 日志、SSE 事件、服务注册 |
| task_service | 5001 | 51061 | 任务执行引擎、评测调度、多轮聚合、分布式协调 |
| e2e_test_service | 5002 | 50051 | 端到端测试、音频引擎、设备驱动、结果采集 |
| api_test_service | 5003 | 51071 | API 测试、并发控制、会话执行 |
| evaluation_service | 5004 | 51091 | 评估维度管理、指标计算（WER/DER/LLM Judge 等） |
| report_service | 5006 | 51068 | 报告生成（异步）与查询、对比分析 |
| algorithm_service | 5007 | 51067 | 被测算法配置、参考参数生成器 |
| auth_service | 5009 | 51069 | 认证 / OAuth / RBAC 角色权限 |
| transfer_agent | 5010 | 51101 | 跨区传输链路的打包、分片、签名、续传与校验 |
| agent_service | 5011 | - | Agent Loop 宿主、REST/SSE 端点、工具网关与审批流 |
| analysis_service | 5012 | - | 订阅执行/评估/任务事件，调用用户模型生成分析结论 |
| audio_service | - | 50052 | 音频播放（gRPC-only） |
| device_service | - | 50053 | 播放 / 环境设备驱动（gRPC-only） |

基础设施：PostgreSQL `5432`、Redis `6379`、RustFS `9000`（控制台 `9001`）；前端 React 独立部署 `15173`。

## 快速开始

### 环境要求

- Python 3.10+
- Docker Desktop（容器化后端 + PostgreSQL / Redis / RustFS 由 compose 托管）
- 宿主机声卡 + FFmpeg（`audio_service` 真实放音）、Android Platform Tools（E2E 用）

### 安装与启动

```bash
cd Intelligent-Audio-TEST

# 1. 后端依赖
pip install -r requirements.txt

# 2. 配置环境变量（数据库/认证模式等）
cp .env.example .env

# 3. 初始化数据库表（详见下方「数据库初始化与迁移」）
python scripts/create_all_tables.py

# 4. 唯一启动入口：Docker 栈（含音频数据面）+ 宿主机 e2e/audio_agent/device
#    开发/测试用隔离库 intelligent_audio_test_test（真实库栈走查显式 --allow-shared-db）
python stack.py up --test-db
```

`stack.py` 是唯一启停入口，旧脚本（`stack_ctl.ps1`、`_stack_start.cmd`、
`run_all.py`、`scripts/host_audio_service/*.cmd`）已删除：

| 命令 | 说明 |
|---|---|
| `python stack.py up` | compose 起栈（分离模式，含音频数据面 audio_service）+ 宿主机 e2e/device/audio_agent（目标为共享业务库时被 INT-453 守卫拒绝，需 `--test-db` 或 `--allow-shared-db`） |
| `python stack.py up --build` | 先重建镜像再起 |
| `python stack.py up --test-db` | 整栈切隔离测试库 `intelligent_audio_test_test`（实机链路回归 / 集成冒烟 / 验收） |
| `python stack.py up --allow-shared-db` | 显式放行连共享业务库 `intelligent_audio_test`（真实库栈 / 走查专用，默认拒绝） |
| `python stack.py up --audio-mode shim` | Windows 音频栈楔死时用影子 pyaudio（硬件放音不可用） |
| `python stack.py status` | 容器 + 宿主服务状态 |
| `python stack.py health` | HTTP `/health` + gRPC / 基础设施 TCP 探测 |
| `python stack.py down` | 优雅停宿主服务 → compose down（保留数据卷） |
| `python stack.py restart host` | 只重启宿主 e2e/audio_agent/device |
| `python stack.py restart e2e` | 只重启宿主 e2e（:5002/:50051） |
| `python stack.py logs api_gateway -f` | 容器日志；`logs audio` 看宿主 audio_agent 日志 |
| `python stack.py build api_gateway` | 只构建指定镜像（委托 `docker/build_stack.py`） |

说明：

- **INT-453 启动守卫（测试/业务库隔离）**：共享实现 `shared/utils/db_guard.py`，
  覆盖 `stack.py up` / `stack.py restart host|all|e2e|audio|device`、
  `docker/run_stack.py up` 与 `host_onestart.py start|restart host|all`。启动前检查
  目标库（`stack.py`/`run_stack.py` 取 `POSTGRES_DB`：进程环境 > `docker/.env` >
  仓库根 `.env` > 默认 `intelligent_audio_test`；宿主链另叠加 `remote.env` 的
  `DATABASE_URL`）。目标为共享业务库 `intelligent_audio_test` 且未显式
  `--test-db` / `--allow-shared-db` 时，打印 `[abort] INT-453 启动守卫…` 并返回非 0
  （零进程零写入）。放行方式：
  - `--test-db`（或等价 `IAT_TEST_DB=1`，或 `POSTGRES_DB=intelligent_audio_test_test`）：
    整栈切隔离测试库 `intelligent_audio_test_test`（`host_onestart.py` 同时把
    `plan.runtime_values['DATABASE_URL']` 换库名为隔离库）；
  - `--allow-shared-db`（或等价 `IAT_ALLOW_SHARED_DB=1`）：仅真实库栈/走查显式放行；
  - **宿主链/执行机链**（`stack.py` 宿主服务、`host_onestart.py`）在进程环境未设
    `IAT_ALLOW_SHARED_DB` 时还会读取 `logs/host_services/remote.env` 的
    `IAT_ALLOW_SHARED_DB=1` 放行（进程环境显式 0/false 优先于 remote.env）；方案甲
    `autostart.ps1` 红线资产保持原样，执行机经 remote.env 放行（owner B 口径）；
  - `status` / `health` / `down` / `logs` / `build` / `tunnel` / `plan` 不启动服务，不受守卫影响。
- `docker/run_stack.py` 环境变量优先级：进程环境（shell / `--test-db` 注入）>
  `docker/.env` > 仓库根 `.env`，进程环境最高。
- 端口口径不在脚本里硬编码：`stack.py` 与 `docker/run_stack.py` 都按
  `docker compose config` 的解析结果取宿主端口（`docker/.env`），宿主服务环境由
  `scripts/host_services/control.py` 统一注入。
- 前端 React 独立部署（`docker/deploy_demo_frontends.ps1` → `:15173`），不在 compose 内。
  `iat-react-frontend` 是脚本直接 `docker run` 的独立容器，因此 Docker Desktop 里
  与 `intelligent-audio-test` compose 组分开显示（compose 内置前端是 `:8080`）。
- `real_stack.py` 是另一套连真实业务库、端口整体 +700 的独立栈（multica loop 使用），
  与主入口无关，不随 `stack.py` 启停。

启动后地址（以 `python stack.py status` 为准）：API Gateway `http://localhost:15000`、
RustFS Console `http://localhost:9001`、前端 `http://localhost:15173`。

## 数据库初始化与迁移

> ⚠️ 迁移脚本需要 `ALTER TABLE` 排他锁。**在服务运行期间执行可能被阻塞**（本次排查发现的 `created_by_user_id 不存在` 等报错，正是迁移未执行导致），建议在服务停止或低峰期执行。所有脚本均为幂等（`IF NOT EXISTS` / 已存在即跳过），可重复执行。

### 1. 建表

```bash
python scripts/create_all_tables.py
```

用 SQLAlchemy `Base.metadata.create_all()` 创建所有 ORM 表。**约定：模型变更后新增列，一律通过迁移脚本落地，禁止修改此脚本。**

### 2. 迁移脚本（按目录时间顺序执行）

| 目录 | 脚本 | 说明 |
|------|------|------|
| 202608 | [remove_foreign_keys_and_soft_delete.py](scripts/migrations/202608/remove_foreign_keys_and_soft_delete.py) | 12 步：删除全库外键约束、补软删除列（deleted/deleted_at）、补审计列（created_by/updated_by_user_id）、建 RBAC/OAuth 表、建软删除索引 |
| 202608 | [add_laboratory_tables.py](scripts/migrations/202608/add_laboratory_tables.py) | 实验室 / 环境设备相关表 |
| 202608 | [add_audit_columns.py](scripts/migrations/202608/add_audit_columns.py) | 补齐剩余审计/软删除列并为主键列建索引（覆盖 TASK_TAGS、TEST_CASE_TAGS 等全量表，`--dry-run` 可预览缺失） |
| 202608 | [add_reevaluated_at.py](scripts/migrations/202608/add_reevaluated_at.py) | `test_tasks` 重新评估标记列（reevaluated_at / reevaluation_count） |
| 202608 | [fix_audio_tags_types.py](scripts/migrations/202608/fix_audio_tags_types.py) | 修复 audio_tags 类型不一致 |
| 202608 | [fix_partial_unique_indexes.py](scripts/migrations/202608/fix_partial_unique_indexes.py) | 修复局部唯一索引与软删除冲突 |
| 202608 | [seed.py](scripts/seed.py) | 统一配置种子（替换原 19 个 `seed_*.py`）：RBAC / 用户 / 算法定义与参数 / 评估维度与参数 / 参数映射 / 参数策略与绑定 / 系统选项 / 实验室与设备，数据源 [seed_data.json](scripts/seed_data.json)；按目标库列类型序列化 JSON/JSONB 列（含 system_options.value 等），默认只读预览，`--apply` 执行，`--only <段>` 只跑指定段 |
| 202609 | [add_pass_threshold_to_eval_params.py](scripts/migrations/202609/add_pass_threshold_to_eval_params.py) | 评估参数 pass_threshold 列 |
| 202610 | [drop_apis_api_url.py](scripts/migrations/202610/drop_apis_api_url.py) | 移除被测 API Master 入口 URL（先回填 api_endpoints 首项，后删 `apis.api_url`；INT-1361） |

执行示例：

```bash
python scripts/migrations/202608/remove_foreign_keys_and_soft_delete.py
python scripts/migrations/202608/add_audit_columns.py              # 可加 --dry-run 先预览
python scripts/migrations/202608/add_reevaluated_at.py
python scripts/migrations/202609/add_pass_threshold_to_eval_params.py
python scripts/seed.py                                             # 预览配置种子（不写库）
python scripts/seed.py --apply                                     # 写入配置种子
```

新增迁移约定：复制现有脚本风格（psycopg2 直连 + savepoint 逐表回滚 + SKIP 跳过），放入 `scripts/migrations/YYYYMM/`，脚本内注明用途与幂等性。

## 测试流程

1. **用例管理**：创建测试用例，配置音频、参考参数、评估维度、干扰项（支持用例共用与分组）
2. **算法配置**：通过动态表单接入被测算法（HTTP/SSE/gRPC）
3. **设备管理**：扫描并注册被测设备（Android/HarmonyOS）与播放/环境设备
4. **任务执行**：
   - E2E：编排音频播放 → 设备自动化 → 录音采集 → 评估（支持重跑、重新评估、重新提取、任务合并）
   - API：多路并发调用被测接口 → 结果采集 → 评估
5. **报告对比**：任务级/用例级/标签级对比，时间轴说话人自动匹配

## 配置说明

主配置在 [.env](.env)（模板：[.env.example](.env.example)）。关键项：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DATABASE_URL` | `postgresql://...` | PostgreSQL 连接串 |
| `REDIS_URL` | `redis://localhost:6379` | Redis 地址 |
| `OSS_ENDPOINT` | `http://localhost:9000` | RustFS 地址 |
| `OSS_ACCESS_KEY` / `OSS_SECRET_KEY` | `intelligent_audio_test` / `intelligent_audio_test666` | RustFS 凭据 |
| `AUTH_MODE` | `off` | 认证模式：`dev`(本地OAuth) / `prod`(华为云OAuth) / `off`(无认证) |
| `AUTH_LOGIN_FAILURE_LIMIT_ENABLED` | `true` | 登录失败限流开关（置 `false` 关闭；详见 docs/部署指南.md §4.1） |
| `AUTH_LOGIN_FAILURE_MAX_ATTEMPTS` | `5` | 登录失败限流阈值：账号+IP 在窗口内失败达阈值即锁定（第 N 次仍 401/403，第 N+1 次起 429） |
| `AUTH_LOGIN_FAILURE_WINDOW_SECONDS` | `60` | 登录失败统计窗口（秒） |
| `AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS` | `60` | 达阈值后临时锁定（秒）；多副本为每进程独立计数，后续可换 Redis/共享存储 |
| `DISTRIBUTED_COORDINATOR_ENABLED` | `true` | Redis 分布式锁/信号量，Redis 不可达自动降级 |
| `LOG_LEVEL` | `INFO` | 日志级别 |

## 开发约定

- **后端 DDD 分层**：`interfaces/`（API/gRPC 路由）→ `application/`（用例编排）→ `domain/`（实体/事件/DTO）→ `infrastructure/`（持久化/适配器）
- **枚举化 / 配置化**：业务状态一律使用枚举（[shared/models/common_enums.py](shared/models/common_enums.py)），禁止魔法数字 / 魔法字符串
- **端口集中注册**：[shared/config/service_ports.py](shared/config/service_ports.py)，禁用散落硬编码
- **gRPC proto** 位于 [shared/proto/](shared/proto/)，修改后需重新生成 Python 桩代码（`grpc_tools.protoc`）
- **前端 DDD 分层**（`frontend-react/src/`）：`app/`（装配/路由守卫）→ `components/` + `features/`（展示层，按页组织）→ `application/`（Query hooks 编排）→ `domain/`（零依赖领域模型，camelCase）→ `infrastructure/`（api/adapters/dto/stores，唯一接触 snake_case 的层）
- **命名规范**：后端模型 `shared/models/`，DTO 命名采用 camelCase；前后端字段经 `keyTransform` 适配

## 目录导航

```
Intelligent-Audio-TEST/
├── api_gateway/            # API 网关（路由/WS/SSE/鉴权）
├── task_service/           # 任务执行引擎
├── e2e_test_service/       # 端到端测试
├── api_test_service/       # API 测试
├── evaluation_service/     # 评估维度
├── report_service/         # 报告生成
├── algorithm_service/      # 算法配置
├── auth_service/           # 认证 / RBAC
├── audio_service/          # 音频播放（gRPC-only）
├── device_service/         # 设备驱动（gRPC-only）
├── agent_service/          # 灵犀 Agent Loop / 工具网关 / 审批流
├── analysis_service/       # LLM 分析编排（事件驱动）
├── transfer_agent/         # 跨区传输链路
├── frontend-react/         # React 19 + Rsbuild 前端
├── shared/                 # 跨服务共享：models / config / proto / clients / agent_tools
├── scripts/                # 建表、迁移、Seed 脚本、门禁脚本
├── tests/                  # 单测 / 集成 / 实机验收用例（规范见 tests/README.md）
├── docker/                 # Docker 部署编排与镜像
├── docs/                   # 系统架构 / DDD / RBAC / OAuth 等设计文档
└── doc/                    # 功能设计文档（按模块分目录）
```

## UI 验收

旧 `tests/ui/`（Selenium + 旧 Vue 套件）已退役删除；UI 验收入口为
[`tests/e2e/playwright/`](tests/e2e/playwright/README.md)（React 前端真实浏览器 E2E）：

```bash
python docker/run_stack_iso.py up --name qa-e2e-iso --offset 2600 --auth-mode dev
E2E_ENABLE=1 E2E_BASE_URL=http://127.0.0.1:10680 E2E_API_URL=http://127.0.0.1:7600 \
  E2E_USERNAME=admin E2E_PASSWORD='<隔离栈 dev 种子口令>' \
  python -m pytest tests/e2e/playwright -q
python docker/run_stack_iso.py down --name qa-e2e-iso -v --yes
```

默认被 `pytest tests` 全量回归 skip，需 `E2E_ENABLE=1` 显式开启；只允许回环地址 +
隔离测试库（`intelligent_audio_test_test`）硬门禁。运行说明与套件索引见
[`tests/README.md`](tests/README.md)「UI 验收入口」节与 [`tests/e2e/playwright/README.md`](tests/e2e/playwright/README.md)。

## CI

GitHub Actions 工作流见仓库根 [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)（push 到 `V10.11.2` / `main` 及 PR 触发）：

- **后端**：Python 3.12 + `requirements.txt`，运行核心单元测试子集（含拆分后纯函数模块的 `tests/unit/common/test_refactor_helpers.py`）。
- **前端**：Node 22 + pnpm 11，执行 `pnpm install --frozen-lockfile`、`pnpm typecheck` 与重构相关 vitest 用例（`--pool=threads`）。

## 相关文档

- [部署与运行指南](docs/部署指南.md)（Docker 栈 / 宿主执行器 / ASR）
- [系统架构](docs/系统架构.md) / [微服务](docs/微服务.md) / [DDD 重构](docs/DDD重构.md)
- [RBAC 权限划分](docs/RBAC权限划分.md) / [OAuth](docs/oauth.md) / [迁移验证报告](docs/迁移验证报告.md)
- [分布式协调器](docs/分布式协调器.md)
- [数据库设计](doc/数据库设计文档/数据库设计.md) / [数据库迁移文档](doc/数据库设计文档/数据库迁移文档.md)
- [后端设计文档](doc/总架构/后端设计文档.md) / [分布式部署文档](doc/总架构/分布式部署文档.md)
- [服务拆分方案](doc/总架构/服务拆分方案.md)
- [gRPC Proto 接口](shared/proto/README.md)
- [口径与集成约定](docs/口径约定.md)（时间戳 / 枚举归一 / 合并与 cherry-pick 验证）
- [前端开发规范](frontend-react/AGENTS.md)
- [测试隔离规范](tests/README.md)