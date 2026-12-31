# tests/e2e — React 前端性能、无障碍与故障注入（QA 性能/韧性卡）

只对**隔离本地 Docker 栈**（回环地址 + 隔离测试库 `intelligent_audio_test_test`）运行的
只读探测脚本。不写库、不改生产代码；所有故障注入在浏览器侧用 `page.route()` 完成，
写接口一律拦截在浏览器内：`/api/option/` 的任意非 GET 请求由专门 handler fulfill/挂起，
其余非 GET 请求由兜底路由 abort 并计数，绝不 continue 到真实后端。

> 旧 `tests/ui/`（Selenium + 旧 Vue 套件）已退役删除；**本目录是唯一 UI 验收入口**：
> 主入口为 [`playwright/`](playwright/README.md)（`E2E_ENABLE=1 pytest tests/e2e/playwright`
> + 隔离栈硬门禁），其余脚本为只读性能/故障注入探针。总览与运行命令见
> [`tests/README.md`](../README.md)「UI 验收入口」节。

## 套件索引

- `tests/e2e/playwright/`：V10.11.2 真实浏览器 **Playwright E2E 回归套件**（pytest 直接运行，
  `E2E_ENABLE=1 pytest tests/e2e/playwright -q`），覆盖登录/导航/任务/用例/算法/报告/设置脏表单/故障注入/
  2-Way 视口×主题矩阵与 P2 正向回归；自带「回环 host + 隔离测试库（共享库永不豁免）」硬门禁、
  P0–P3 浏览器护栏、失败脱敏截图/Trace 与 `qa_e2e_` 前缀数据自建自清。默认被 `pytest tests` 全量回归 skip，需 `E2E_ENABLE=1` 显式开启；详见
  [`playwright/README.md`](playwright/README.md)。本目录下其余脚本为性能/无障碍/故障注入只读探针，
  两者互相独立。
- 本目录脚本保持只读探测口径，详见下文。

## 脚本

| 脚本 | 覆盖 | 产物 |
| --- | --- | --- |
| `qa_perf_cwv_ux.py` | 10 条主路由冷加载 LCP/CLS、侧栏 SPA 切换 INP、20 次路由切换 JS heap 采样、对比度（浅/深）、重复 `<main>`/无标签控件/破图/脏文本、移动端横向溢出与 <44px 热区 | `tests/artifacts/qa_perf/cwv_ux.json` + 截图 |
| `qa_perf_resilience.py` | 429（列表/状态初始化）、502/503（列表/配置）、503（配置表单未保存保留，断言 1 次写请求且收到 503）、慢提交零重复（断言 1 次写请求）、慢「对比报告」筛选（仅挂起 report_type=comparison 请求，徽章按 `data-slot="report-stats-row"` / `data-slot="report-stats-badge"` 定位，等四枚徽章渲染完成）+ 快速切回「全部报告」（放行旧响应前注入唯一标记报告，断言 href/徽章/主区文本不回写且标记不可见）、第三方/CDN 屏蔽 | `tests/artifacts/qa_perf/resilience.json` + `resilience/*.png` |

`tests/artifacts/` 已在 `.gitignore` 中忽略。截图与 JSON 仅留工作树，不提交。

## 隔离门禁（硬门禁）

两个脚本启动前（登录/启动浏览器之前）经 `tests/perf/stack_guard.py` 统一校验 `--base`
（内部复用 `tests/security/stack_guard.py` 新口径 e11c9c481 的常量/回环判定/取值口径）：

1. host 默认仅限回环地址（`localhost` / `localhost.localdomain` / `127.0.0.0/8` / `::1`）；
   仅显式设置 `SEC_ALLOW_NON_LOCAL_HOST` 可放宽 host 校验（输出 `[WARN][GATE]`），且仅放宽 host；
2. `GET <base>/health`（前端 nginx 反代到本栈网关）的 `database` 必须等于
   `shared.constants.database.ISOLATED_TEST_DB_NAME`（`intelligent_audio_test_test`）；
   共享业务库**永不豁免**（`SEC_ALLOW_SHARED_STACK` 已废止、不再读取，旧
   `SEC_ALLOW_NON_LOOPBACK` 也已失效）；
3. `SEC_ALLOW_NON_LOCAL_HOST` 接受 `1` / `true` / `yes` / `on`，其它值视为未设置；默认
   fail-closed，不满足直接 `SystemExit`（非 0）并提示先起隔离栈。

> 为什么不能在共享库上跑：`intelligent_audio_test` 是负责人业务库。CWV 探针会加载真实列表/
> 报告数据并触发筛选请求，故障注入虽在浏览器侧拦截写入，但仍会把共享栈拖入高并发/429 场景，
> 干扰同栈其它 E2E/回归 run 并污染负责人数据环境；一律用隔离栈。

## 先起隔离栈

```bash
# 从仓库根目录（Intelligent-Audio-TEST/）；compose project 名只允许 [a-z0-9-]
python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev
```

隔离栈前端地址 `http://127.0.0.1:10880`（网关 `http://127.0.0.1:7800`，库
`intelligent_audio_test_test`）。全新库数据量小，空态/列表行数会与现役栈不同。

## 依赖与账号

- Python 默认解释器需装 `playwright`（本机 1.63 + chromium）。
- 登录账号默认 `admin`（隔离栈 `AUTH_MODE=dev` 由 db_bootstrap 种子；口令走环境变量）。
- 口令不写死、不落盘：用环境变量 `UI_TEST_PASSWORD` 或 `--password` 传入。

## 跑法（隔离栈，仓库根目录）

```bash
export UI_TEST_USERNAME=admin
export UI_TEST_PASSWORD='<隔离栈账号口令>'
python tests/e2e/qa_perf_cwv_ux.py --base http://127.0.0.1:10880 --username "$UI_TEST_USERNAME"
python tests/e2e/qa_perf_resilience.py --base http://127.0.0.1:10880 --username "$UI_TEST_USERNAME"

# 清理
python docker/run_stack_iso.py down --name qa-perf-iso -v --yes
```

## 门禁自检（应拒绝）

```bash
# 指向共享现役栈（database=intelligent_audio_test）→ 退出非 0 并提示先起隔离栈
python tests/e2e/qa_perf_cwv_ux.py --base http://localhost:15173
python tests/e2e/qa_perf_resilience.py --base http://localhost:15173
```

## 说明与限制

- axe-core 未离线安装（`frontend-react/node_modules` 不在本工作树）：无障碍以等价检查替代
  （重复 `<main>`、无名称按钮/链接/输入框、图片 alt、对比度/WCAG 相对亮度计算）。
  渐变背景按钮（如「灵犀Agent」白字）会被对比度算法误报，已在解读时剔除。
- 本项目为全中文单语应用，i18n 键对齐与未翻译文本检查不适用。
- 弹窗裁切仅尝试打开「新建分组 / 创建新任务」，当前版本未弹出 `role=dialog` 元素，未做完整弹窗裁切矩阵。
- 内存采样基于 CDP `HeapProfiler.collectGarbage` + `Runtime.getHeapUsage`，同一浏览器上下文 SPA 切换 20 次。
- 隔离栈若未构建/未启动前端容器，则两个 e2e 脚本无法运行，需在报告中注明跳过原因。
- 快速筛选用例说明：当前 `application/reports/use-report-list.ts` 的 `queryFn` 不接收/透传
  AbortSignal（`fetchReportList(query)` 未带 signal），因此不存在「旧请求被取消」分支；
  用例只验证切换完成后放行旧「对比报告」响应不回写界面（before 快照 → fulfill → after，
  断言 href / 统计徽章选中态 / 主区文本不变），且回切「全部报告」可能复用首屏 React Query
  缓存而不产生新网络请求。
- 空库区分力：隔离栈新库 0 报告时全部/对比列表皆空，fulfill 前会改写旧对比响应体注入一条
  唯一标记报告（`QA_PERF_STALE_MARKER_<ts>`，`name/task_name` 为该标记），若旧响应被回写
  界面必然出现标记并改变 mainText；`ok` 要求 `marker_injected` 且 `marker_visible_after=false`。
- 统计徽章定位：统一用前端 `883cf52be` 起的稳定 `data-slot` 属性——
  `[data-slot="report-stats-row"] [data-slot="report-stats-badge"]`（四枚徽章按钮，保留
  `aria-pressed`/`title`）。**不要裸用 `button[aria-pressed]`**：reports 页的
  `report-filter-toolbar`（视图切换）、`report-hero`（类型/状态 chips）、
  `generate-report-dialog`、`report-compare-dialog` 也有 `aria-pressed` 按钮会误命中。
  `ReportStatsRow` 加载骨架态只有根节点（`data-slot="report-stats-row"`）没有徽章按钮，
  快照/点击前需等待四枚徽章渲染完成（`wait_stats_badges_ready`）。
- 隔离栈实跑记录（2026-12-30）：qa-perf-iso（offset 2800，库 intelligent_audio_test_test）
  实跑 `qa_perf_resilience.py` 结果 **8/8 PASS**（此前 429_dashboard_status_init 的失败系旧前端
  不含 dashboard 429 降级修复所致）。**被测前端构建 git sha：`eeae0b6de`**（基于 `46d3f8cef`，
  前端源码与 `46d3f8cef` 一致，含 `935362bf7`/`1991d6502` dashboard 429 显式降级修复；本分支
  仅改 tests/，不改生产代码）。该记录早于 data-slot 选择器迁移：迁移后隔离栈前端构建须包含
  `883cf52be`（`ReportStatsRow` 的 `data-slot`），否则徽章定位会等不到四枚徽章。建议后续
  `docker/run_stack_iso.py` 在 plan/日志中记录前端构建 git sha，避免旧前端假失败（本分支不改工具）。
