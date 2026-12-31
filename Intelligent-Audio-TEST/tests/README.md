# 测试隔离规范（INT-163）

并行回归命令与隔离口径的唯一来源。历轮回归中「单文件全绿、并行/共进程红」
的假失败反复消耗逐轮人工归因（int152 / int146 / int145 / int107 / int68 /
int120 族），本规范固化其根因结论与收敛手段。

## UI 验收入口（旧 tests/ui 已退役）

旧 `tests/ui/`（Selenium + 旧 Vue 页面对象 / probe / smoke / run_gate 套件）已退役删除。
其中仍被其它套件复用的共享工具已迁至 `tests/support/`：

| 模块 | 用途 | 现调用方 |
|---|---|---|
| `tests/support/api_client.py` | RSA-OAEP 登录 + 测试数据自建自清 REST 客户端 | `tests/perf/*`、`tests/verify/*`、`tests/agent_eval/domains/*`、`scripts/smoke_gate.py` |
| `tests/support/bootstrap.py` | 隔离库 RBAC 种子 + admin 自举 | `scripts/smoke_gate.py` |
| `tests/support/parallel_stack.py` | 并行隔离栈启动器（端口 +1000，隔离库 `intelligent_audio_test_test`） | `scripts/smoke_gate.py`、`tests/unit/infra/test_parallel_stack_shift.py` |

**现役 UI 验收入口 = `tests/e2e/playwright/`**（真实浏览器 Playwright 套件，React 前端）：

```bash
# 1) 起隔离栈（回环地址 + 隔离测试库 intelligent_audio_test_test；compose project 名只用 [a-z0-9-]）
python docker/run_stack_iso.py up --name qa-e2e-iso --offset 2600 --auth-mode dev

# 2) 显式开启 E2E 并指向隔离栈（凭据走环境变量，不落盘）
export E2E_ENABLE=1
export E2E_BASE_URL=http://127.0.0.1:10680
export E2E_API_URL=http://127.0.0.1:7600
export E2E_USERNAME=admin
export E2E_PASSWORD='<隔离栈 dev 种子口令>'
python -m pytest tests/e2e/playwright -q

# 3) 清理隔离栈（含数据卷）
python docker/run_stack_iso.py down --name qa-e2e-iso -v --yes
```

- 默认被 `pytest tests` 全量回归 skip，需 `E2E_ENABLE=1` 显式开启；会话启动即执行「回环 host +
  隔离库」硬门禁（共享业务库永不豁免），不满足直接 exit 2 不跑任何用例。
- 套件覆盖、门禁口径与环境变量表见 [`e2e/playwright/README.md`](e2e/playwright/README.md)；
  性能/无障碍/故障注入只读探针见 [`e2e/README.md`](e2e/README.md) 与 [`perf/README.md`](perf/README.md)。
- 旧 `tests/ui/` 的历史验收/设计记录保留在 `doc/验收/*`、`doc/矩阵测试/*` 与 `docs/oauth.md`
  历史章节中，仅作留档，不再维护。

## 回归口径

```
python -m pytest tests -q -n 8 --dist loadgroup
```

- **默认离线**：不含实机栈用例（tests/api 默认 skip，见下）。栈恰好在跑
  也不再改变结果——同一条命令在同一代码状态下必须产出同一结论。
- 实机验收（直击运行中的 V9.7.31 栈）：`RUN_LIVE_STACK=1` 显式纳入
  tests/api，仍受 require_backend 版本标记约束。
- **测试进程默认 gRPC 端口**：`tests/conftest.py` 顶层在 `shared.infrastructure.config`
  首次导入前注入缺省 `AUDIO_SERVICE_GRPC_PORT=50054` / `TASK_SERVICE_GRPC_PORT=53061`
  （优先级：shell 显式 env > `logs/host_services/remote.env` 显式值 > compose 发布口
  探测 > 常量兜底；数据面 audio 默认口绝不写回宿主 audio_agent 的 50052，task 探测值
  仍为容器内口 51061/51xxx 段时回落 53061），覆盖 pytest 主进程与 xdist worker，避免
  全量回归把 ListAudios / StreamAudioByPath 打到宿主 audio_agent 报 Method not implemented。
  注意：**执行机隧道口不在 `remote.env` 显式给出时会落到本机 dev 常量 50054/53061**，
  执行机需在 `logs/host_services/remote.env` 显式给出这两个端口（或进程环境显式注入）。
- 已知非隔离红例不在本规范收敛范围：tests/integration/test_task_execute_
  real_chain.py（int118，回归指引已登记的实机链用例）。

## 隔离单元 = 文件（conftest 默认分组）

`tests/conftest.py` 在 `--dist loadgroup` 下把每个测试文件默认成组
（`xdist_group(file:<相对路径>)`）：同文件用例固定同 worker、按收集序执行，
等价于单文件运行；跨文件并行不受影响。

原因（INT-163 实证）：load 调度会把同文件用例拆到不同 worker，每个
worker 各自重跑 module fixture（全新种子库），凡测试间存在序依赖的文件
即并行假失败——int107 第二例（依赖首例播种行）、int152 同名可重建例
（依赖首例软删）单独运行即 1:1 复现并行失败。跨文件共享进程级库并依赖
播种顺序的族（auth / g3 / int147 / int72）仍走 conftest
`_XDIST_GROUP_RULES` 显式跨文件组，优先于默认文件组。

新增测试文件无需登记分组；只有「多文件共享同一进程级库且互相依赖播种
顺序」时才在 `_XDIST_GROUP_RULES` 加显式组。

## 用例编写要求

1. **用例自足**：不得依赖同文件前序用例的副作用。需要种子行/前置状态时
   在本用例内幂等播种（先查后插）或写入模块 fixture。
2. **共享库内不假设空库**：进程级共享 sqlite 文件库下，其它文件的行可能
   已在表内。断言用「种子前基线相对差值」或唯一后缀命名（`_RUN` / uuid）
   + 按名过滤，禁止裸 `count()==N` / 按无后缀名查唯一行。
3. **文件内需要固定 magic id 的**（如 int107 的 91070001）：播种幂等且每
   用例执行前自播种，不依赖兄弟用例。

## 共享进程库四类陷阱（历史归因）

| 类别 | 机制 | 收敛手段 |
| --- | --- | --- |
| 进程级 sqlite 文件库 | conftest 的 `DATABASE_URL` 兜底在进程内首个 import 冻结；文件内 `setdefault` 恒为 no-op，同 worker 全部文件共享同一库文件 | 默认文件分组 + 基线相对断言（上文） |
| 模块级单例 / 全局后台线程 | `get_db_handler()` 日志 worker 等跨文件存活，污染事件计数/捕获断言 | tests/unit/conftest.py 的 `_quiesce_global_log_worker` autouse 清理，勿删 |
| **真实 Redis** | 键空间跨 worker、与实机栈全局共享：DistributedLock（lock:spl:calibration:{api_id}）并发抢锁 → 409 假失败（int68 实证）；stats 缓存键同理 | 业务测试内打桩（int68 的 `_stub_calibration_redis_lock`）；必须触真库的用例用专用 scratch 键 + 用例前后删除（int204 的 scratch_redis 范式），Redis 不可用 skip |
| 环境变量残留 | 见下节 DATABASE_URL 陷阱 | 不在 shell 预置任何业务环境变量跑 pytest |
| **.env 注入（INT-342）** | 单测 import 服务 app.py（app.py 顶部 load_dotenv('.env')）把本机 .env 全量键注入 pytest 进程；服务 Config 类属性首导入即冻结 → 后序用例的「默认配置」断言被先序文件的注入值污染（int342 实证：UI_CAPTURE_MODE 经服务 app 导入泄漏，test_int296 单跑过全量挂） | tests/conftest.py 的 INT-342 守卫：会话启动快照业务键基线，收集期逐模块导入后 + 每用例 setup 前回退基线（shell 显式预置值不在清理范围）；测试用例严禁依赖 .env 注入值，改环境一律 monkeypatch |

## ⚠️ DATABASE_URL 陷阱（勿在 shell 预置）

跑 `tests/unit/` 认证族（test_auth_* / test_g3_* / test_int147_* 等）及
一切带 `os.environ.setdefault('DATABASE_URL', ...)` 的测试文件时，**不要
在 shell 里预置/导出 `DATABASE_URL`（含 `.env` 的值）**：预置后各测试文件
的 `setdefault` 全部失效，用例会连上真实 dev 库并写入测试行
（INT-147 自测期实证：92 测试用户 + 27 测试提供方残留，已按标记清理）。
正常裸跑即可：`python -m pytest tests/unit/...`。conftest 会自行兜底进程
级临时 sqlite 文件库，xdist worker 各得独立库。

## 测试/业务库隔离（INT-246）

共享业务库 `intelligent_audio_test` 是负责人数据所在库，**pytest 与 agent
冒烟一律禁写**；集群另有隔离测试库 `intelligent_audio_test_test` 专供
实机链路回归 / 集成冒烟 / 验收。库名常量唯一来源：
`shared/constants/database.py`。

- **pytest 会话守卫**（tests/conftest.py）：生效 DATABASE_URL 指向共享
  业务库时整个会话拒绝启动（宁可拒绝，绝不静默写业务库）——上节「勿在
  shell 预置」由此获得机器强制兜底。裸跑（sqlite 兜底）与显式指向隔离
  测试库均放行。
- **实机门禁**（tests/api/conftest.py + api_gateway /health 的 database
  字段）：`RUN_LIVE_STACK=1` 时栈必须已切隔离测试库（database ==
  intelligent_audio_test_test），指向共享库或缺字段（旧栈）一律 fail。
- **实机冒烟标准流程**：
  1. `python stack.py up --test-db` —— 整栈切隔离库起栈
  2. 需要种子时以 `DATABASE_URI` 指向隔离库重播 `scripts/migrations` 下
     seed_*.py
  3. `RUN_LIVE_STACK=1 python -m pytest tests/api -q`（或手动冒烟）
  4. `python scripts/reset_test_db.py` —— 冒烟后清库（TRUNCATE 全表，
     硬拒共享库名）
- **集成推送门禁四步冒烟**（INT-314，登录→建用例→dry 执行→报告）：
  `python scripts/smoke_gate.py` 一键执行——并行隔离栈（端口 +1000）上
  自动完成前置引导与四步断言，数据自建自清，详见 `docs/回归测试指引.md`
  「推送前冒烟门禁」节；与上列全栈口径互补（前者门禁用并行栈不重启共享栈）。
- 共享库仅允许冒烟验收的**只读探测**与负责人手动操作；历史残留清理走
  `scripts/migrations/202610/cleanup_int246_smoke_residue.py`（软删 =
  回收站语义）。

## 实机栈用例（tests/api）

- 默认全部 skip（`_live_stack_gate`），回归信号与栈启停解耦。
- 实机验收：`python stack.py up --test-db` 起栈后
  `RUN_LIVE_STACK=1 python -m pytest tests/api -q`（可叠加 `-n 8`，但注意
  用例间共享栈内业务数据，写入型用例以唯一后缀命名）；栈指向共享业务库
  时门禁直接 fail（INT-246）。

## 新增用例 checklist

- [ ] 单文件运行全绿（`python -m pytest tests/unit/<module>/test_xxx.py -q`）
- [ ] 无跨用例序依赖；magic id 用例内幂等自播种
- [ ] 断言基线相对或按唯一名过滤；不假设共享库为空
- [ ] 不触真实 Redis（或走 scratch 键 + 清理 + 不可用 skip）
- [ ] 不要求 shell 预置环境变量
- [ ] 实机栈用例放 tests/api 并接受 RUN_LIVE_STACK 门控

## tests/unit 模块目录（按被测领域归类）

`tests/unit/` 按领域分 21 个模块目录；测试文件放对应模块下的 `test_*.py`，共享夹具/替身
留在 `tests/unit/` 根（`conftest.py`、`int2451_agent_fakes.py`、`oauth_fixture_cleanup.py`）。
新增用例请放进对应模块目录（模块归属 = 主要被测服务/域；跨服务纯函数助手放 `common/`）：

| 目录 | 覆盖领域 |
|---|---|
| `agent/` | agent_service：Agent Loop、Skill/MCP、工具网关、审批流、Auto 模式、Provider、记忆、沙箱 |
| `auth/` | auth_service / OAuth / RBAC / 登录 / token / 用户与租户 |
| `task/` | task_service：任务执行/调度/取消停止、重新评估/重提取、cherry-pick、日志分页与生命周期可见性 |
| `testcase/` | 用例 CRUD / 导入导出 / 收藏回收站 / 标签分组 / 版本修订 / 快照 |
| `evaluation/` | evaluation_service：评估维度/分类、评估策略、turn_eval、评分与重评估执行 |
| `algorithm/` | algorithm_service：算法定义、参数策略、参考参数、字段映射、输出字段配置 |
| `report/` | report_service：报告生成/详情/对比/分享、Report Studio 文档与导出、统计 |
| `benchmark/` | Benchmark 排行/基线导入/发布报告 |
| `audio/` | audio_service：音频 CRUD/导入/标签/可见性、SPL/RMS 换算、播放与渲染 |
| `device/` | device_service：设备/驱动/环境设备、拒识轮驱动、同 SN 步骤锁、设备 UI |
| `api_test/` | api_test_service：API 任务执行器/轮次驱动、适配器注册表、协议流式 |
| `realtime/` | Realtime（WS/VAD/调速/打断）测试（API/E2E 侧与 mock 传输） |
| `e2e/` | e2e_test_service：E2E 执行器/轮次/播放设备/结果收口 |
| `gateway/` | api_gateway：路由/校验/鉴权中间件/代理/健康检查/部署接线 |
| `transfer/` | transfer_agent：数据包导出/导入/增量传输/分片/恢复 |
| `storage/` | 对象存储/本地存储/归档/日志落盘与审计读取 |
| `grpc/` | gRPC 传输/协议/超时与消息上限/proto 兼容 |
| `migration/` | 建表/迁移脚本、表数守卫、引导链注册 |
| `analysis/` | analysis_service：LLM 分析结论解析/数据版本/归属 |
| `common/` | 跨服务纯函数助手（service_helpers_batch*、refactor_helpers 等） |
| `infra/` | shared 基础设施：配置/环境/日志/DB 会话/脚本入口与**用例卫生守卫** |

`tests/unit/infra/test_hygiene_guards.py` 为轻量防腐守卫（静态扫描 + quarantine 校验），
日常跑 `python -m pytest tests/unit/infra/test_hygiene_guards.py -q --strict-markers`。

## 用例维护 / 7 天隔离制 / 防腐红线

- 清单与规则见 [quarantine.md](quarantine.md)（`@pytest.mark.quarantine` 标记，
  CI 门禁用 `-m "not quarantine"` 排除；nightly 另有独立非阻断步骤跑 `-m "quarantine"`
  暴露真实状态；登记后 7 天内必须修复，确认为生产缺陷则转缺陷卡并保留隔离，**守卫会检查过期**）。
- **禁止项（守卫静态扫描）**：
  - 无理由的永久 `@pytest.mark.skip` / 无 `reason` 的 `skipif`/`xfail`、无消息的 `pytest.skip`；
  - 在断言里硬编码注册表计数（如 `len(mcp_registry.TOOLS) == 208`）：统一从
    `tests/support/agent_tool_counts.py` 常量或运行时注册表推导；
  - 参数化 `ids` 依赖时间戳/随机值/内存地址/对象字节（如 xlsx 二进制）：必须给稳定 `ids`；
  - 引用已删除/改名的模块或仓库路径（守卫扫描 import 与路径字面量，合成路径走白名单）；
  - quarantine 登记/标记一致性与 7 天过期、README 模块目录完整性。
- **评审约定（人工复核，守卫暂未自动扫描）**：
  - `time.sleep` 盲等（只等明确 UI/网络/事件信号；现有 sleep 属基线存量，新增需说明）；
  - 测试写仓库根目录（产物/导出目录必须落 `tmp_path`，如 `REPORT_STUDIO_EXPORT_DIR`）；
  - 依赖共享 sqlite 执行顺序/全局状态：需要独立 DB 的用例用 `isolated_sqlite_db` 夹具
    （`tests/unit/conftest.py`，`tmp_path` 文件库 + 完整恢复全局 engine/SessionFactory）。
- 新增/重命名/删除生产模块、注册表、表结构或文档时：**同 PR** 同步更新/迁移对应测试与
  `tests/README.md` / `tests/quarantine.md`；CI 门禁口径见 `.github/workflows/{ci,nightly}.yml`
  （PR 跑核心子集+守卫+收集一致性；nightly 跑 `tests/unit -n 8 --dist loadgroup -m "not quarantine"
  --strict-markers` 全量，并另设非阻断步骤跑 `-m "quarantine"` 暴露隔离用例真实状态）。
