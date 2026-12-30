# V10.11.2 安全攻防测试 + 静态/依赖检查报告

- 分支：`ydz-auto/qa-security-p3-polish`，基于 `94f45aa49`，与 `46d3f8cef` 无冲突（含 SEC-01~12 后端修复与隔离栈工具修复；安全套件 `e11c9c481` 已合入 `76497de2d`）。
- 仅操作本机**隔离** Docker 测试栈（`qa-sec-iso`，offset 2400，库 `intelligent_audio_test_test`，端口 7400/10480/7401/7404/7406/7407/7409）；套件硬拒绝共享业务库 `intelligent_audio_test`（INT-246，永不豁免）。
- 未改业务生产代码、未推送；未访问非本机；未做 DoS/压测。
- 自建资源统一 `qa_sec_` 前缀；账号经管理员接口软删，SEC-08 音频/上传行与 `/tmp` 目标自动清理，隔离栈测完已 `down -v`（容器/卷/网络为 0）。
- 可重复套件：`tests/security/`（`test_blackbox_security.py`、`test_static_hygiene.py`、`stack_guard.py`、`static_scan.py`、`sec_helpers.py`、`conftest.py`、`README.md`）。当前结果：**42 passed, 0 xfailed**（SEC-01~13 均已在 HEAD 修复并移除 xfail；见下方 SEC-13 说明）。

---

## 一、静态检查与供应链（第 1 层）

### 1. 后端
- 仓库无 `pyproject.toml` / `ruff.toml` / `.flake8` / `mypy.ini` / `bandit.yaml`；已补装并实测 `ruff 0.17.8` / `bandit 1.9.4` / `mypy 2.5.0` / `pip-audit 2.10.1`（装在当前 Python 用户 site-packages，未改 conda env 基线），以下按工具默认口径运行：
  - **ruff**：`ruff check .` 默认规则集 27,800 条（生产代码非 tests/scripts 20,302）；经典核心 `--select E4,E7,E9,F` 2,001 条（生产 1,064）。Top：F401 unused-import 980、F811 redefined-while-unused 278、E402 223、F405 116、F841 111、F821 undefined-name 50（生产 47 个唯一位置）、E722 bare-except 15；全规则集下 S110 try-except-pass 375、S112 44。高风险关注点：F821/F405/F722 潜在运行时 NameError、E722。
  - **bandit**：后端 15 个包（排除 shared/proto）共 409 条 = HIGH 9 / MEDIUM 71 / LOW 329。9 个 HIGH 全为 B324 hashlib 弱哈希（稳定 ID、文件 MD5 校验、日志去重指纹等非密码学用途，建议 `usedforsecurity=False`）；MEDIUM 重点：B608 字符串拼接 SQL 30、B104 绑定 0.0.0.0 19（容器服务预期）、B310 urlopen 8、B108 临时目录 7、B306 mktemp 3、B314 XML ElementTree 2、B113 无 timeout 请求 2；B105 hardcoded_password_string 35 为 LOW/中置信度需抽样复核。
  - **mypy**：无配置；`--ignore-missing-imports` 范围 `api_gateway shared auth_service` 共 622 error，Top 错误码 attr-defined 120 / str 93 / arg-type 79 / union-attr 75 / assignment 68 / int 62 / name-defined 43；Top 文件 `_audio_converters.py` 82、`auth_handlers/__init__.py` 64、`auth_service/interfaces/grpc/servicers.py` 44。仓库无类型基线，建议对新增/修改模块增量启用。
  - **pip-audit**：`-r requirements.txt`（解析最新，103 依赖）1 个漏洞包 `pillow==13.0.0`（1 条，暂无修复版本）；当前 conda 环境（242 依赖）12 个漏洞包共 113 条：pillow==12.3.0 43、filelock==3.32.2 39、PyJWT==2.13.0 15（修复 2.14/2.15）、urllib3==2.7.0 3（修复 2.8.0）、hydra-core 3、dnspython 2、certifi/msgpack/pip/setuptools/werkzeug/transformers 各 1。`requirements.txt` 未锁版本，建议锁定并纳入 CI。
- `pip check`：3 条既有依赖冲突（`aliyun-python-sdk-core`/jmespath、`eventlet`/greenlet、`numba`/numpy）。
- 自写 AST 补充扫描（`tests/security/static_scan.py`，2919 个跟踪 .py）：`eval`/`exec` 0；yaml 不安全反序列化 0；pickle/marshal 0；`verify=False` 0；生产动态 SQL f-string 0；`shell=True` 1（仅测试）；未发现私钥/云凭据/模型 Key 入库；`git ls-files` 无 `.env`（仅 4 个 `*.example`）。

### 2. 前端（`frontend-react`）
- 无 eslint / oxlint 配置与依赖，未运行。
- `pnpm typecheck`：首次因缺 `routeTree.gen.ts` 报 70 条级联错误；先 `pnpm build` 生成后 `tsc -b` **0 error**。
- `pnpm build`：成功；`dist` 8.7 MB，总产物 **8535.6 kB / 2734.6 kB（gzip）**，最大单块 `async/2.*.js` **2074.2 kB**；**无 `.map`/sourceMappingURL**；产物内未检出默认密钥/口令。
- `pnpm audit`（**修复前审计快照**；当前 `package.json` 已升级 `dompurify@3.5.2` / `katex@0.19.5`）：npmmirror 无 audit 端点；改用 npmjs 成功：**49 advisories / 3 critical + 12 high + 24 moderate + 10 low**（728 依赖）。快照中直接生产相关：`dompurify@3.4.13`（HIGH/LOW，修复 ≥3.5.0 / 3.4.16+）、`katex@0.17.0`（LOW，修复 ≥0.18.2）、`ws`（经 socket.io-client，HIGH，修复 ≥8.23.0）；构建/CLI 传递链另含 `minimist`/`cross-spawn`/`vite` 等（见 SEC-13）。
- i18n：`frontend-react/AGENTS.md:26,86` 明确全中文硬编码、无 i18n 框架/键/翻译文件；i18n 键值对齐检查 N/A（既定契约）。

### 3. 仓库卫生
- 未提交真实 `.env`/私钥/云凭据；`.env.example`、`docker/.env*.example` 含开发缺省凭据与占位密钥（仅示例）。
- 前端 nginx 安全响应头、生产 compose fail-open 默认、CORS、登出/改密吊销、SSRF、路径穿越、类型校验等 SEC-01~12 问题已由 HEAD `94f45aa49` 修复并由回归用例覆盖；SEC-13 依赖升级已由 `f99c00c36` 合入。

---

## 二、用例与验证结果

### 1. 初轮基线（`ad7d0aaec`，历史记录）
- 安全相关单测 `tests/unit/auth tests/unit/gateway tests/agent_mcp tests/agent_sandbox`：1150 passed, 19 skipped, 1 failed（`int297` 日志残留污染，既有环境噪声）。
- `scripts/sandbox_gate.py --tier t1`：121 passed，无遗留容器；T2 因本机无 runsc 跳过。
- `scripts/run_agent_eval.py --sandbox-tier t1`：4/5 PASS，compaction 层环境性失败（待复核）。

### 2. 本分支验证（HEAD `94f45aa49` 基线 + 隔离栈）
- 隔离栈 `qa-sec-iso`（offset 2400，库 `intelligent_audio_test_test`，`AGENT_ENABLED=true` 且配置 local `INTERNAL_EVAL_CONFIG_TOKEN`）：
  - `pytest tests/security -q` → **42 passed, 0 xfailed**（SEC-01~12 修复回归全部通过；SEC-13 前端依赖亦已在 HEAD `f99c00c36` 升级为 dompurify 3.5.2 / katex 0.19.5，原 strict xfail 实测 XPASS，已按「HEAD 已修项不再 xfail」移除 xfail 并改为普通回归断言）。
  - 共享库门禁：`SEC_GATEWAY=http://localhost:15000`（`intelligent_audio_test`）直接 `pytest.fail` 并提示先起隔离栈；即使设置已废止的 `SEC_ALLOW_SHARED_STACK=1` 仍拒绝。
  - 非本机 host：默认 fail；仅显式 `SEC_ALLOW_NON_LOCAL_HOST=1` 放行（旧名 `SEC_ALLOW_NON_LOOPBACK` 不再生效），数据库隔离校验仍强制。
  - SEC-08 teardown 自动清理后隔离库 `audios/upload_files/upload_tasks` 残留 0、容器内 `/tmp/qa_sec_pytest_*` 为 0。
- 护栏/卫生单测：
  - `pytest tests/unit/auth/test_security_sec_fixes.py::TestSecurityStackGuard -q` → 5 passed（按更严口径更新）；
  - `pytest tests/unit/infra/test_hygiene_guards.py -q` → 10 passed（修复 `stack_guard.py` 无消息 `pytest.skip` 与参数化 id 含 `uuid` 字面量两处卫生守卫失败）。

---

## 三、黑盒攻击面测试矩阵（接口 × 负向类别）

| 攻击域 | 覆盖接口/载荷 | 结果 |
| --- | --- | --- |
| 未认证访问 | `/auth/me|users|roles`、tasks/testcases/audios/devices/reports/definitions/logs/agent/*/option/* 等 16 个接口 | 通过：全部 401；`/system/health` 公开 200 |
| 伪造/篡改 Token | `alg:none`、错误签名、过期 exp、篡改真实 JWT payload、空 Bearer | 通过：全部 401 |
| 身份头伪造 | 无 token / guest token + `X-User-Id`、`X-User-Is-Admin`、`X-Username`、`X-Tenant-Id` | 通过：401 / 403；`/me` 仍为 guest 身份且无 `*` |
| 账号枚举 | 不存在用户 vs 错误密码 | 通过：均 401，detail/code 一致 |
| RBAC 纵向 | guest/tester/device 访问 admin-only 用户/角色/供应商管理；guest 业务接口；device 算法写；tester 任务/日志/Skill | 通过：越权 403，合法 200（`AGENT_ENABLED=false` 时按 503 `AGENT_DISABLED` 显式判定，非放行） |
| IDOR 横向 | tester_a 私有 testcase 被 tester_b/guest/device 读取/修改/删除、列表检索；access-token 跨用户读写删 | 通过：读取 404/403，写删被拒，列表不泄漏；access token 跨用户 404，删除后 401 |
| 会话吊销 | logout 后旧 JWT、改密后旧 JWT、改密后 `/auth/refresh` | 通过：旧 JWT 立即 401，refresh 拒绝（SEC-01/02 已修复） |
| Cookie 属性 | 登录/刷新响应 | N/A：全链路 Bearer + localStorage，无 Set-Cookie |
| OAuth/OIDC | 开放重定向 `redirect_uri=https://evil.example`、PKCE `plain` 参数、篡改/`alg:none` state、state 重放、未知提供方 | 通过：固定回调地址、忽略外部 redirect_uri/PKCE 参数、非法 state 拒绝、state 一次性消费（SEC-03 已修复） |
| OAuth Discovery / SSRF | `POST /auth/oauth/admin/discovery` 指向 `127.0.0.1:5000/health` | 通过：拒绝内网/回环目标（SEC-04 已修复） |
| Webhook/HMAC/内部桥接 | 媒体下载缺失/篡改/换路径 token、`/audios/download` 穿越、`/api/internal/eval-config`、MCP 工具调用 | 通过：token 篡改/换路径 401、穿越 403、缺失对象 404（SEC-05 已修复）、内部端点无/错 token 401/403（未配置 token 的 fail-closed 503 显式 skip）、MCP 越权 isError |
| 注入/输入滥用 | XSS 存储媒体类型、SQLi、非法 UUID/负数/超长 ID、畸形 JSON、畸形导入、路径穿越、SSRF、路径穿越上传、非法 group_id | 通过：JSON 响应、参数化查询、畸形输入 4xx、下载穿越 403、url-import 禁内网（SEC-07）、上传 register 拒绝绝对路径（SEC-08）、类型混淆 4xx（SEC-06）、非法 group_id 4xx（SEC-11） |
| 护栏/隔离 | 共享库/非本机 host/`SEC_ALLOW_SHARED_STACK` 废止开关 | 通过：共享库永不豁免（INT-246），非本机需 `SEC_ALLOW_NON_LOCAL_HOST=1` 且仍需隔离库 |
| 多端/直连隔离 | 15009/15001/15006/15007/15004 直连 `/api/v1/*` | 通过：业务路由 404，仅 `/health`、`/openapi.json`（匿名 schema 暴露为观察项） |

---

## 四、确认的安全问题清单（残留）

无。SEC-01~12 已由 HEAD `94f45aa49` 修复并转为普通通过回归断言；SEC-13 亦由 HEAD 已合入的
`f99c00c36`（dompurify 3.5.2 / katex 0.19.5 / pnpm-workspace overrides）修复，原 strict xfail
实测 XPASS，已按 HEAD 已修项口径改为普通回归断言。以下为观察项（未单列为缺陷）：

### 观察项（未单列为缺陷）
- 登录无失败次数限流/锁定：仅存在未消费的系统选项 `security.rate_limit`；密码经 RSA-OAEP 传输但可被暴力尝试。
- guest 可创建/管理自己的 Agent 供应商与调用受限工具前的 REST 均二次鉴权（与 RBAC 文档 `agent:provider:manage` 口径不一致，代码注释说明为按 owner 隔离的有意设计）。
- `/docs`、`/redoc`、`/openapi.json` 在 `PUBLIC_PATHS` 公开，匿名可得接口 schema（P3 信息暴露）。
- 上传 `upload/init` 接受 `.exe` 文件名、`file_size=-1`/`1e15` 等（仅建任务，不落文件；merge 端校验音频内容）。
- 密码最短长度默认 6（`AUTH_PASSWORD_MIN_LENGTH`），偏弱。

---

## 五、未覆盖项与建议
1. **未做**：T2/runsc 逃逸真机（本机无 runsc）；真实 IdP OAuth 端到端（用本地桩验证 state/redirect/PKCE）；真实 ZIP 炸弹/超大上传（DoS 限制）；webhook 类端点（网关无对外 webhook，transfer_agent gRPC 未暴露）；多租户全接口矩阵；前端浏览器级 XSS 执行验证（验证了后端 JSON 与 DOMPurify 版本/用法）。
2. **建议**：将 ruff/bandit/mypy/pip-audit 纳入 CI 并锁定依赖版本；补登录失败限流；`requirements.txt` 锁版本与 wheel 锁文件；`/docs` 等 schema 端点生产环境收敛；修复 Dockerfile.frontend 未拷贝 pnpm-workspace.yaml 导致 `pnpm install --frozen-lockfile` 失败（见验证备注）。
3. 复跑注意：`tests/security` 每次创建 `qa_sec_` 前缀账号并在结束软删；SEC-08 teardown 自动硬删隔离库音频/上传行并清 `/tmp` 文件（失败会告警）；无法用 Docker CLI 时按 `tests/security/README.md` 手动兜底。

---

## 六、清理情况
- 隔离栈 `qa-sec-iso` 已执行 `run_stack_iso.py down --name qa-sec-iso -v --yes`，容器/卷/网络残留均为 0；现役 15000 栈未被修改。
- 隔离库自建用户、分组、用例、OAuth 提供方、音频/上传行与 `/tmp` 测试文件均已清理，活动残留 0。
