# Playwright 真实浏览器 E2E 套件（React 前端 V10.11.2）

对**隔离本地 Docker 测试栈**（回环地址 + 隔离测试库
`intelligent_audio_test_test`）的真实浏览器回归套件。pytest 直接运行，基于
Playwright Chromium 同步 API。**默认被 `pytest tests` 全量回归跳过**，需显式设置
`E2E_ENABLE=1` 才会执行（见「默认跳过与显式开启」）。

## 硬门禁（回环地址 + 隔离测试库；共享库永不豁免）

复用安全套件统一护栏 `tests/security/stack_guard.py`（新口径 e11c9c481）：
`support/config.py` 直接 import 其 `is_loopback_url` / `_env_flag` /
`validate_health_database` / `ENV_ALLOW_NON_LOCAL_HOST` / `ENV_ALLOW_SHARED_STACK`；
在**会话启动、任何浏览器/API/写操作之前**执行
（`support/config.py` 的 `_local_only` / `assert_isolated_stack`，
`conftest.py` 的 `pytest_sessionstart`）。默认 fail-closed：

1. **地址守卫**：`E2E_BASE_URL` / `E2E_API_URL` 的 host 默认仅限回环地址
   （`is_loopback_url`：`localhost` / `localhost.localdomain` / `127.0.0.0/8` / `::1`）。
   仅显式设置
   `SEC_ALLOW_NON_LOCAL_HOST`（取 `1`/`true`/`yes`/`on`，其它值视为未设置）
   可**仅放宽 host 校验**，输出 `[WARN][GATE]`；数据库隔离校验仍强制。
   旧 `SEC_ALLOW_NON_LOOPBACK` 已失效（仅告警、不放宽）。
2. **隔离测试库门禁**：请求 API 网关 `GET /health`（并校验前端 `/health`，若可达），
   `database` 必须等于 `shared.constants.database.ISOLATED_TEST_DB_NAME`
   （`intelligent_audio_test_test`）；校验委托 `validate_health_database`。
   **共享业务库 `intelligent_audio_test` 永不豁免**：即使设置
   `SEC_ALLOW_SHARED_STACK=1` 也拒绝执行，并打印「已废止」`[WARN][GATE]` 告警。
3. 不满足时 pytest 以 **exit code 2** 退出，不跑任何用例、不产生任何写入。

### 为什么不能在共享业务库上跑

`intelligent_audio_test` 是负责人业务库。本套件会：创建 `qa_e2e_<run_id>_*`
任务/用例/分组/标签并删除、触发任务/分组 CRUD、通过 CDP 向
`/api/v1/tasks` 注入 503 故障来验证错误态与重试、对全站页面做对比度/文案/
弹窗扫描。在共享库上执行会污染负责人数据环境、干扰同栈其它 E2E/回归 run；
因此必须使用独立 compose 隔离栈（独立 postgres 卷 + 独立端口段）。

## 运行

```bash
# 在项目根目录（Intelligent-Audio-TEST/）
# 1) 起隔离栈（库 intelligent_audio_test_test；端口段 offset 2600）
#    注意：compose project 名只允许 [a-z0-9-]，故用 qa-e2e-iso（不能用下划线）
python docker/run_stack_iso.py up --name qa-e2e-iso --offset 2600 --auth-mode dev

# 2) 显式开启 E2E 套件 + 指向偏移端口（前端 10680 / 网关 7600），凭据走环境变量
export E2E_ENABLE=1
export E2E_BASE_URL=http://127.0.0.1:10680
export E2E_API_URL=http://127.0.0.1:7600
export E2E_USERNAME=admin
export E2E_PASSWORD='<隔离栈 dev 种子口令>'   # docker/.env DEV_DEFAULT_* / 隔离栈种子

# 3) 跑全量（约 4–6 分钟）
PYTHONUTF8=1 D:/00_env/conda_envs/intelligent_audio_test/python.exe \
  -m pytest tests/e2e/playwright -q

# 4) 清理隔离栈（含数据卷）
python docker/run_stack_iso.py down --name qa-e2e-iso -v --yes
```

只跑某域：`E2E_ENABLE=1 ... -m pytest tests/e2e/playwright/test_auth.py -q`。

### 默认跳过与显式开启（全量回归安全）

仓库默认全量回归命令为 `pytest tests -q -n 8 --dist loadgroup`：`pytest tests`
会收集本目录，但 `conftest.py::pytest_collection_modifyitems` 在未设置 `E2E_ENABLE=1`
时对本目录用例统一加 **skip**（不执行、不 setup ERROR、不影响 `tests/` 其它目录）。
直接运行 `pytest tests/e2e/playwright` 同样需要 `E2E_ENABLE=1`；未开启时全部 skip。
硬门禁 `assert_isolated_stack(settings)` 同时放在 `settings` fixture 中，任何入口
（含 `pytest tests -k ...`、`E2E_ENABLE=1` 选子集）都会在启动浏览器/写操作前执行，
不依赖 `pytest_sessionstart` 的惰性加载时序。

依赖：`pytest`、`playwright`（1.63，已装 chromium）、`httpx`、`cryptography`
（均为 `D:/00_env/conda_envs/intelligent_audio_test` 既有依赖）。
不自动起停容器、不访问非回环地址、不改数据库。

### 门禁自检（应被拒绝）

```bash
# 1) 指向共享现役栈（database=intelligent_audio_test）→ exit 2 + 明确提示
E2E_ENABLE=1 E2E_BASE_URL=http://localhost:15173 E2E_API_URL=http://localhost:15000 \
  python -m pytest tests/e2e/playwright -q

# 2) 共享栈 + 已废止 SEC_ALLOW_SHARED_STACK=1 → 打印「已废止」告警，仍 exit 2 拒绝
E2E_ENABLE=1 E2E_BASE_URL=http://localhost:15173 E2E_API_URL=http://localhost:15000 \
  SEC_ALLOW_SHARED_STACK=1 python -m pytest tests/e2e/playwright -q

# 3) 非回环 host 默认拒绝（旧 SEC_ALLOW_NON_LOOPBACK=1 已失效，仍拒绝）
E2E_ENABLE=1 E2E_BASE_URL=http://<non-local-host>:15173 E2E_API_URL=http://<non-local-host>:15000 \
  SEC_ALLOW_NON_LOOPBACK=1 python -m pytest tests/e2e/playwright -q

# 4) SEC_ALLOW_NON_LOCAL_HOST=1 仅放宽 host：若目标仍是共享库，数据库门禁仍 exit 2
E2E_ENABLE=1 E2E_BASE_URL=http://<non-local-host>:15173 E2E_API_URL=http://<non-local-host>:15000 \
  SEC_ALLOW_NON_LOCAL_HOST=1 python -m pytest tests/e2e/playwright -q
```

### 隔离栈启动提示

`run_stack_iso.py` 的 compose project 名只允许 `[a-z0-9-]`（不能含下划线），
本套件文档统一使用 `qa-e2e-iso` + `--offset 2600`（网关 7600 / 前端 10680）；
全新库 `db_bootstrap` 只种配置类数据，业务行由用例自建（见下节）。

### 凭据与环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `E2E_ENABLE` | 空 | **必须显式设置 `1`（或 true/yes/on）才运行本套件**；未设置时 `pytest tests` 收集到本目录用例统一 skip；与硬门禁相互独立 |
| `E2E_BASE_URL` | `http://localhost:15173` | React 前端（默认仅回环；非回环需 `SEC_ALLOW_NON_LOCAL_HOST=1`，仍强制隔离库） |
| `E2E_API_URL` | `http://localhost:15000` | API 网关（回环地址；门禁校验其 `/health.database`） |
| `E2E_USERNAME` | `admin` | 隔离栈 dev 种子账号（docker/.env `DEV_DEFAULT_USERNAME`） |
| `E2E_PASSWORD` | **无默认，必须设置** | 隔离栈 dev 种子口令；兼容 `UI_TEST_PASSWORD`；套件不内置明文口令（未设置时门禁拒绝） |
| `E2E_HEADED` | 空（headless） | `1` 打开有头浏览器调试 |
| `E2E_ARTIFACT_DIR` | `tests/e2e/playwright/artifacts/run_<时间戳>-<pid>` | 产物目录 |
| `E2E_RUN_ID` | 时间戳 + pid | 测试数据前缀 `qa_e2e_<run_id>_` |
| `SEC_ALLOW_NON_LOCAL_HOST` | 空 | 唯一的 host 放宽开关（`1`/`true`/`yes`/`on`）：仅放宽非本机 host，共享库仍拒绝并输出 `[WARN][GATE]` |
| `SEC_ALLOW_SHARED_STACK` | 空 | **已废止**：不再读取放行，共享业务库永不豁免；设置时仅打印 `[WARN][GATE]` 并仍拒绝 |
| `SEC_ALLOW_NON_LOOPBACK` | 空 | **已失效**：不放宽 host；请改用 `SEC_ALLOW_NON_LOCAL_HOST` |

安全约束：
- 密码只从环境变量读取，不内置明文、不写进日志、截图、findings、报告；
- 登录态 storage_state 仅保存在内存，不落盘；
- 失败 trace 写入前会脱敏（密码、Bearer Token、`access_token`、`password*` 字段）；
- 失败截图里密码框为 `type=password` 掩码；
- 测试数据全部使用 `qa_e2e_<run_id>_` 前缀，用例/会话结束自动清理：
  - 任务：软删 + `DELETE /tasks/{id}/purge` 彻底删除；
  - 用例：软删 + `DELETE /testcases/{id}/purge` 彻底删除；
  - 标签：`DELETE /tags/{id}` 后端为软删，DB 行仍保留；`GET /tags` 无
    `deleted/only_deleted` 参数，**API 不可检出**软删标签行；
  - 用例分组：`DELETE /groups/{id}` 后端为**软删除**（`deleted=true`，DB 行仍保留）；
    `GET /groups` 恒过滤 `deleted=false`（`only_deleted` 仅影响用例计数统计），
    无 hard-purge/软删列表端点，**API 不可检出**软删分组行。
  会话末清理断言可检出残留（tasks/cases 的 active+deleted、reports active+deleted、
  groups/tags 的 active）为 0，并在 `cleanup.json` 的 `soft_deleted_undetectable`
  中如实说明 groups/tags 软删行不可经 API 检出；不写假 0 计数。只清理该前缀，
  不碰既有业务数据。

## 结构

```
tests/e2e/playwright/
├── conftest.py              # 会话门禁、浏览器/登录态/护栏/失败取证/清理/汇总
├── support/
│   ├── config.py            # 地址守卫、隔离库 /health 门禁、环境变量、凭据
│   ├── guardrails.py        # P0–P3 护栏 + DOM 审计 + trace 脱敏 + 汇总
│   ├── known_issues.py      # 已实测基线缺陷登记（E2E-KNOWN-*）
│   ├── api.py               # RSA-OAEP 登录 + 任务/用例/标签/分组自建与清理
│   └── ui.py                # 带重试导航、表单登录、算法选择、弹窗助手、统计徽章 data-slot 助手
├── test_auth.py             # 登录页/错误口令/登录持久化/登出/路由守卫
├── test_navigation.py       # 侧栏 16 入口、顶栏公开页、移动端导航与弹窗视口
├── test_tasks.py            # 任务列表搜索/筛选/页签、收藏/重命名/标签/删除、详情、创建入口
├── test_testcases.py        # 用例分组/标签视图、搜索、新增/编辑/预览弹窗、分组 CRUD
├── test_algorithm.py        # 算法配置列表/搜索/参数策略弹窗、新建校验 + 脏态离开守卫
├── test_reports.py          # 报告中心/展示页空态与统计徽章 data-slot 筛选骨架（empty_state_only）
├── test_ui_matrix.py        # 视口(桌面/移动) × 主题(浅/深) 2-Way 矩阵（4 组）
├── test_settings_resilience.py  # 站点设置脏表单契约、CDP 503 故障注入 + 重试
├── test_p2_fixes_regression.py  # P2 修复正向回归：唯一 main/中文文案/未知用户/对比度/toast 关闭提示
├── coverage-manifest.json   # 路由 → 用例覆盖清单（含未覆盖原因）
└── artifacts/               # 产物（.gitignore 排除，不提交）
```

## 隔离栈全新库的数据适配

隔离栈 postgres 为独立数据卷，`db_bootstrap` 只种配置类数据（RBAC、算法定义、
参数/维度、实验室/设备/API），**没有**任务、用例、用例分组、标签、报告等业务行。
套件因此在需要业务数据的用例内自建唯一前缀数据并在结束清理，不依赖现役栈：
- 任务列表/详情/CRUD：`task_factory` 经 API 建 `qa_e2e_<run>_*` 任务；因 0 用例任务
  会被调度器自动拉起并快速进入终态，用例显式等待终态并覆盖 9 种执行状态映射
  （待执行/排队中/执行中/已完成/执行失败/已暂停/已停止/已跳过/已合并），按实际
  终态验证筛选命中与不匹配状态排除，同时验证「只看收藏」；删除用 UI 确认后
  API 彻底清理。
- 用例/分组/标签：`case_factory` 建分组 + 标签 + 用例；分组/标签筛选、编辑抽屉、
  分组 CRUD 均对自建数据断言；全新库无音源时「预览音频」校验禁用态。
- 报告中心/展示页：隔离全新库 0 报告，只校验空态、计数与筛选骨架；`test_reports.py`
  的「共 0 个报告」断言**前置条件为全新隔离库**（`down -v` 新建栈，不要复用含历史
  数据的旧卷）；报告详情
  （`/report/:id`）与导出/分享弹窗依赖任务执行结果落库，当前未自动造数，已在
  `coverage-manifest.json` 明确标注 `empty_state_only` / `uncovered`（不再用条件
  分支伪装 covered）。
- 登录/导航/算法/站点设置/故障注入不依赖业务数据，直接在隔离库执行。

## 验证记录（2026-12-30）

- 最新全量（复审修复后）：基线 `da9dc5cdc`（`frontend-react`
  源码与 `3c1a41252` 一致、diff 为空；`dist` 入口 `index.9240386cac.js`）、隔离栈
  `qa-e2e-iso`（offset 2600，库 `intelligent_audio_test_test`）：
  `E2E_ENABLE=1 pytest tests/e2e/playwright -q` → **29 passed / 0 failed /
  0 skipped**，耗时 156.20s（用例合计 147.11s），已知基线命中 **无**，
  P3 记录 0；`cleanup.json` 可检出残留全 0，并含 `soft_deleted_undetectable`
  （groups/tags 软删行 API 不可检出说明）。
- 默认回归隔离：`pytest tests -q -k test_login_page_baseline_and_empty_validation`
  （未设 `E2E_ENABLE`）→ **1 skipped**（rc=0，不 setup ERROR）；导出
  `UI_TEST_PASSWORD` 后同样 1 skipped（未 E2E_ENABLE）。`E2E_ENABLE=1` 指向共享栈
  `localhost:15173/15000`：直接运行与 `pytest tests -k ...` 两条路径均被硬门禁
  拒绝（Exit，rc=2），未进入浏览器/写操作。
- `report-center`/`reports` 现为 `empty_state_only`，`/report/:id` 标 `uncovered`。
- 统计徽章定位已迁移到 `data-slot`（前端 `883cf52be` 起）；上述 2026-12-30 全量记录
  早于该迁移，迁移后隔离栈前端构建须包含 `883cf52be` 再复跑。
- 护栏语义（rebase 到 `28d6295c5` 起直接复用 `tests/security/stack_guard.py`，本次复核）：
  门禁矩阵实测（共享现役栈 `localhost:15000` / 非回环 `198.18.0.1:15000`）：
  - 共享栈默认：**exit 2**（`共享业务库永不豁免`，未执行用例/写入）；
  - 共享栈 + `SEC_ALLOW_SHARED_STACK=1`：打印「已废止」`[WARN][GATE]`，仍 **exit 2**；
  - 非回环 host 默认 / 仅 `SEC_ALLOW_NON_LOOPBACK=1`：**exit 2**（旧开关失效并告警）；
  - 非回环 host + `SEC_ALLOW_NON_LOCAL_HOST=1`：打印 host 放宽 `[WARN][GATE]` 后，
    因目标仍为共享库继续 **exit 2**（仅放宽 host，数据库隔离校验仍强制）；
  - `pytest --collect-only` 正常收集 29 条。
- 已知环境噪声：本机 Docker Desktop 端口转发偶发对 `/static/` 静态 chunk 或
  `/api/v1/home/site` 返回 `ERR_CONNECTION_RESET`/`ERR_NO_BUFFER_SPACE`。
  套件对整页导航做重试；这类传输层 reset 与 `ChunkLoadError` 记为 **P3**
  （不阻塞，见 `guardrails.py`）；若页面因此白屏/错误页仍会触发 P0/P2。

## 护栏口径（每条用例自动挂载）

- **P0（失败）**：未捕获 `pageerror`、白屏（可见文本 < 12）、ErrorBoundary 文案、HTTP 5xx。
- **P1（失败）**：非预期 4xx（契约 404：`/reports/by_task/{id}`、`/auth/users/{id}` 除外）、
  请求失败（忽略导航中断 `ERR_ABORTED` 与 SSE；Docker 端口转发对静态 chunk/home/site
  的传输层 reset 记 P3）、未登录访问受保护页时的数据泄漏。
- **P2（失败，已登记基线除外）**：`console.error`、破图、脏文本
  （`NaN`/`undefined`/`Invalid Date`/`[object Object]`/`???`）、未翻译英文 UI 词、
  重复/嵌套 `<main>`、轻量 WCAG AA 对比度审计（< 4.5:1 正文 / < 3:1 大字）。
- **P3（只记录不阻塞）**：横向滚动溢出、弹窗视口裁切 / 内部横向溢出、移动端点击热区
  `< 44×44`。
- **缺陷基线**（`support/known_issues.py`）：**当前基线为空**。原 7 项 P2
  （嵌套 main、Toggle Sidebar/Close 英文、缺失用户「用户#N」、浅/深色对比度、
  标签回退色对比度）已随 `b344a7a7c` 修复验证；`E2E-KNOWN-008`（Sonner toast
  关闭按钮英文 `Close toast`）已随 `3c1a41252` 修复（`closeButtonAriaLabel:
  '关闭提示'`、`containerAriaLabel: '通知'`，容器 aria-label 为 Sonner 固定格式
  「通知 alt+T」），已移出基线匹配并记入 `RESOLVED_ISSUES`。回归重现将作为
  未登记 P2 直接失败；正向断言见 `test_p2_fixes_regression.py`（唯一
  `<main id="content">`、中文「切换侧边栏/关闭」、无「用户#N」且显示「未知用户」、
  浅/深色对比度 ≥4.5:1、toast 关闭按钮「关闭提示」且无 `Close toast`）。

轻量对比度说明：环境离线、无 `axe-core` 包，采用 `guardrails.py` 的
`CONTRAST_AUDIT_JS`（遍历可见文本节点、解析计算后的 `rgb` 前/背景、WCAG 相对
亮度公式，跳过渐变/半透明/禁用/sr-only 元素）。未引入 axe-core 完整规则集（见
`coverage-manifest.json`「未覆盖」）。

## 失败取证与产物

- 失败用例：`artifacts/run_<id>/<用例>_<hash>/`
  - `failure.png`（密码框掩码）、`trace.zip`（已脱敏）、`findings.json`、`error.txt`
- 所有用例：`artifacts/run_<id>/records/<nodeid>.json`（含已知基线与 P3 命中）
- 运行汇总：`artifacts/run_<id>/summary.json`、`summary.md`
- 数据清理结果：`artifacts/run_<id>/cleanup.json`

`artifacts/` 不应提交（已放 `.gitignore`）。

## 约定与维护

- 定位优先级：`aria-label` / `role` + 名称 / `id` / 稳定 `placeholder` / 既有
  `data-testid` / 稳定 `data-slot`；不绑定哈希 CSS 类名与 DOM 下标。
- 报告中心统计徽章行（`ReportStatsRow`，前端 `883cf52be` 起）：统一用
  `[data-slot="report-stats-row"] [data-slot="report-stats-badge"]`（四枚徽章按钮，保留
  `aria-pressed`/`title`）定位，`support/ui.py` 提供 `wait_stats_badges_ready` /
  `stats_badge_locator`。**不要裸用 `button[aria-pressed]`**：`report-filter-toolbar`
  （视图切换）、`report-hero`（类型/状态 chips）、`generate-report-dialog`、
  `report-compare-dialog` 也有 `aria-pressed` 按钮会误命中。加载骨架态只有根节点、
  没有徽章按钮，断言/点击前先等四枚徽章渲染完成。隔离栈前端构建须包含 `883cf52be`。
- 等待策略：`domcontentloaded` + 显式选择器/正文/接口响应（`expect_response`），
  不使用 `networkidle`（页面有 SSE 长连接）；15173 偶发首次导航挂起由
  `support/ui.py::goto_url` 重试 3–4 次兜底。
- 写操作只用于本 run 前缀的自建数据（任务/用例/标签/分组），用例自清；
  既有业务数据只读。
- 运行顺序：默认串行（测试间共享同前缀清理）；不要加 `-n` 并行跑同一前缀。
