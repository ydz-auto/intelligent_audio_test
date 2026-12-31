# tests/perf — 性能与只读金丝雀脚本

只对**隔离本地 Docker 栈**（仅限回环地址：`localhost` / `localhost.localdomain` / `127.0.0.0/8` / `::1` + 隔离测试库 `intelligent_audio_test_test`）操作的
只读基准/巡检脚本；不写库、不提交产物。

| 脚本 | 用途 | 备注 |
| --- | --- | --- |
| `readonly_load.py` | 只读接口基线负载（20 并发 × 每接口 200 请求）与突发/恢复（定时并发 15s） | `baseline` / `burst` 两模式；`--strict` 未达门槛非 0 退出；结果 JSON 经 `--report` 输出到 `tests/artifacts/qa_perf/` |
| `microbench_auth.py` | 热点纯函数微基准：JWT HS256 签发/校验、bcrypt 校验、RSA-OAEP 解密、PEM 加载、200 条列表 JSON 序列化 | 纯 CPU，不连业务接口；仍先过隔离门禁（`--api` 或 `QA_PERF_API_BASE` 指向的栈需为隔离库） |
| `canary_readonly.py` | 第 7 层发版后只读金丝雀（本地替身）：`/health`、关键页面可达、静态资源缓存/压缩头、安全头现状 | 默认仅回环 + 隔离库；`--allow-remote` 仅放宽 host（数据库仍须隔离库，共享库永不豁免）并写入报告 target 标注；生产金丝雀需生产地址与书面授权 |
| `logs_load.py`（既有） | 日志域 `/logs`、`/logs/stats` 压测 | 口令需显式 `--password` 或环境变量，脚本内默认账号不适用于当前本地库 |
| `cherry_pick_candidates_latency.py`（既有） | 挑选合并候选聚合耗时（只读 DB） | 需宿主可连 5432 与相关 gRPC 端口；device 端口未映射时自动降级 |
| `int2047_tag_acl_refresh_ab.py`（既有） | 标签快照 TTL 刷新 A/B | 依赖旧版 clone（`D:\00_code\V9.7.31\...`）与新 task_service；旧实现解析为空时不通过 |

## 隔离门禁（硬门禁）

`readonly_load.py`、`microbench_auth.py`、`canary_readonly.py`（以及 `tests/e2e` 两个脚本）
共用 `tests/perf/stack_guard.py`，该模块直接复用安全套件 `tests/security/stack_guard.py`
（新口径 e11c9c481）的常量（隔离库名/环境变量名）、`is_loopback_url` 回环判定、`_env_flag`
取值口径与 `validate_health_database` 共享库拒绝语义，仅额外封装 `/health` 探测重试与
`allow_non_local_host` 调用方开关（canary `--allow-remote`）；启动前统一执行：

1. **仅限回环 host**：目标 host 默认仅限回环地址（`localhost` / `localhost.localdomain` /
   `127.0.0.0/8` / `::1`）；仅显式设置
   `SEC_ALLOW_NON_LOCAL_HOST`（或 canary `--allow-remote`）可放宽 host 校验（输出
   `[WARN][GATE]`），且**仅放宽 host**，数据库隔离校验仍强制生效。
2. **仅隔离测试库，共享业务库永不豁免**：`GET <api>/health` 的 `database` 必须等于
   `shared.constants.database.ISOLATED_TEST_DB_NAME`（`intelligent_audio_test_test`）；
   `SEC_ALLOW_SHARED_STACK` 已废止、不再读取，即使设置也不放行共享业务库（旧
   `SEC_ALLOW_NON_LOOPBACK` 同样不再生效）。
3. host 放宽开关接受 `1` / `true` / `yes` / `on`（忽略大小写），其它值视为未设置；**默认
   fail-closed**，不满足直接 `SystemExit`（非 0）并提示先起隔离栈。共享业务库
   `intelligent_audio_test` 上压测/探测的风险由操作者承担，禁止默认放开。
4. `canary_readonly.py --allow-remote` 仅放宽 host 校验（等价 `SEC_ALLOW_NON_LOCAL_HOST`；
   共享库仍拒绝），并在输出打印告警、在报告 `target` 中记录 `allow_remote` /
   `bypassed_non_local_host` / `health_database` / `env_allow_non_local_host` /
   `deprecated_allow_shared_stack_env_ignored`。

> 为什么不能在共享库上压测/写入：`intelligent_audio_test` 是负责人业务库（含既有任务/报告/
> 账号数据）。性能压测的高并发负载会拖慢同栈其它 E2E/回归 run 并污染延迟统计；任何写入或
> 故障注入还可能破坏既有业务数据。隔离栈使用独立 compose project + 独立 postgres 数据卷 +
> 独立端口段，跑完即毁。

## 先起隔离栈

```bash
# 从仓库根目录（Intelligent-Audio-TEST/）；compose project 名只允许 [a-z0-9-]
python docker/run_stack_iso.py up --name qa-perf-iso --offset 2800 --auth-mode dev
# 或把现役栈切隔离库（共享宿主进程形态）：
python stack.py up --test-db
```

`--offset 2800` 端口映射：网关 `7800`、前端 `10880`、Postgres `8232`、Redis `9179`、
RustFS `11800/11801`、gRPC 端口段 `52851-53869`。全新隔离库由 `db_bootstrap` 自举，
数据量远小于现役库，延迟/分页行为与现役栈不同属正常。

> 已知环境差异（2026-12-30 实测，均属起栈工具/环境、非本目录脚本问题）：
> - compose project 名只允许 `[a-z0-9-]`，`--name qa_perf_iso` 会被拒绝，请用 `qa-perf-iso`；
> - 本机 Docker Compose v5.6 要求 `--profile` 置于 `up` 之前，而 `run_stack_iso.py` 当前拼成
>   `up -d --profile ...` 会报 `unknown flag: --profile`；
> - 工作树无 `docker/.env` 时需导出 `STORAGE_LOCAL_HOST_DIR`（如 `F:/00_static/static`），
>   且需给 `AUDIO_SERVICE_PUBLISHED_PORT` 偏移（base 50054 + offset，否则与现役栈 50054 冲突）；
> - `eval_server` 在 dev 叠加层固定映射 8888，与现役栈冲突时需本地覆盖端口；
> - 全新库 `scripts/seed.py` 对 `system_options.value` 等 JSON 列直接传 Python bool/dict，
>   psycopg2 报 `column is of type json but expression is of type boolean`，需本地临时修 seed
>   或修复后重建 `db_bootstrap`（勿把临时补丁提交进仓库）。
> 遇到时可临时设置上述环境变量并以上述同样的 `-f docker-compose.yml -f docker-compose.dev.yml
> -f docker-compose.iso.yml` + `--profile container-e2e` 顺序手动起栈（不改仓库工具脚本）。

## 跑法（隔离栈，仓库根目录）

```bash
# 账号/口令走环境变量，不落盘、不打印；隔离栈默认引导 admin（AUTH_MODE=dev）
export UI_TEST_USERNAME=admin
export UI_TEST_PASSWORD='<隔离栈账号口令>'
export QA_PERF_API_BASE=http://127.0.0.1:7800

python tests/perf/readonly_load.py baseline --base "$QA_PERF_API_BASE" --username "$UI_TEST_USERNAME" \
    --concurrency 20 --requests 200 --report tests/artifacts/qa_perf/iso_load_baseline.json
python tests/perf/readonly_load.py burst --base "$QA_PERF_API_BASE" --username "$UI_TEST_USERNAME" \
    --concurrency 60 --duration 15 --recovery-concurrency 20 --recovery-requests 60 \
    --report tests/artifacts/qa_perf/iso_load_burst.json

python tests/perf/microbench_auth.py --api "$QA_PERF_API_BASE" --iterations 200
python tests/perf/canary_readonly.py --frontend http://127.0.0.1:10880 --api "$QA_PERF_API_BASE"

# 清理
python docker/run_stack_iso.py down --name qa-perf-iso -v --yes
```

### 限流与请求节拍（429 观测结论）

网关默认限流（`RATE_LIMIT_ENABLED=true`，owner 已确认阈值：身份桶 50rps/burst100、
IP 桶 150rps/burst300）按 **Bearer token 身份** 建桶，且同一身份桶跨接口共享
（默认 `RATE_LIMIT_RULES` 为空 = 统一阈值，不按 endpoint 分桶）。`readonly_load.py`
全流程使用同一个 `admin` token：对空库/缓存命中的快接口（`/algorithm/options`、
`/home/stats/summary` 等），20 并发 × 200 请求无间隔会在 <1s 内打满身份 burst，
随后出现 429 属**预期限流行为**，不是限流实现缺陷，也不应通过放宽默认阈值规避。

- 按真实节拍压测（保留限流开启）：`--pace-ms >= 450`（20 worker；通用公式
  `pace_ms >= 1000 × 并发数 / 50 − 平均延迟`。350ms 在非满桶起步或持续压测下
  仍可能超过 50rps 触发 429）。脚本默认 `--pace-ms 0` 保持历史无间隔行为。
- 需要压接口吞吐上限（绕过限流观测查询性能）：在**隔离栈**网关临时设
  `RATE_LIMIT_ENABLED=false`（只重建 api_gateway 容器），压测后恢复；不要对共享栈操作。
- `burst` 模式门槛本就允许 200/409/429（优雅限流），`baseline` 门槛要求全 200；
  若 baseline 在限流开启下出现 429，先按上两条对齐节拍/隔离开关再判定接口性能。

### 门槛口径（`readonly_load.py`）

- **baseline**：全部请求 200（直接判 `ok == total`，不依赖四舍五入后的 `success_rate`），
  且 `client_4xx == 0`、`server_5xx == 0`、无超时/网络错误；本地读接口 P95 < 100ms、P99 < 250ms。
- **burst / recovery**：0 `5xx` / 超时 / 网络错误；状态码仅允许 200 或优雅限流 409/429。
- 默认仅打印 `PASS/FAIL` 汇总并以 0 退出；加 `--strict` 时任一采样未达门槛退出码为 1
  （适合门禁接入）。

## 门禁自检（应拒绝）

```bash
# 指向共享现役栈（database=intelligent_audio_test）→ 退出非 0 并提示先起隔离栈
python tests/perf/readonly_load.py baseline --base http://127.0.0.1:15000
python tests/perf/microbench_auth.py --api http://127.0.0.1:15000
python tests/perf/canary_readonly.py --frontend http://localhost:15173 --api http://localhost:15000

# 开关语义自检（安全套件新口径 e11c9c481，共享库永不豁免）
# - 设置 SEC_ALLOW_SHARED_STACK=1：共享库仍被拒（已废止、不再读取）
# - 仅设 SEC_ALLOW_NON_LOCAL_HOST：仅放宽非本机 host，共享库仍被拒
# - canary --allow-remote：仅放宽 host，共享库仍被拒，并在报告 target 标注
```

## 口径

- 账号：本地栈 `AUTH_MODE=dev`，当前库可用账号为 `admin`（admin 角色）；口令仅经环境变量/CLI
  传入，不写入脚本、报告、截图或日志。
- 压测只针对只读 GET 接口，规模适中；产物统一落 `tests/artifacts/qa_perf/`（已 gitignore）。
- 真实生产金丝雀需要生产地址与书面授权；`canary_readonly.py` 默认 fail-closed，需显式
  `--allow-remote`（仅放宽 host）或设置 `SEC_ALLOW_NON_LOCAL_HOST`，目标仍必须是隔离测试库
  （共享业务库永不豁免），并在输出/报告 target 标注风险。
