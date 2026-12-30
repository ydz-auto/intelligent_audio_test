# V10.11.2 安全攻防测试 + 静态/依赖检查报告

- 工作树：`qa-security`（基于 `V10.11.2` `ad7d0aaec`），仅操作 localhost 本地 Docker 测试栈（15000/15173/15001/15004/15006/15007/15009）。
- 未改生产代码、未提交/推送；未重启/停止容器；未访问非 localhost；未做 DoS/压测。
- 自建资源统一 `qa_sec_` 前缀；账号经管理员接口软删，音频/上传文件/分块任务行已硬删，活动残留 0。
- 可重复套件：`tests/security/`（`test_blackbox_security.py`、`test_static_hygiene.py`、`static_scan.py`、`sec_helpers.py`、`README.md`）。当前 `pytest tests/security`: **28 passed, 14 xfailed**（xfail 即已确认缺陷，strict=True）。

---

## 一、静态检查与供应链（第 1 层）

### 1. 后端
- 仓库无 `pyproject.toml` / `ruff.toml` / `.flake8` / `mypy.ini` / `bandit.yaml`；conda 环境 `D:/00_env/conda_envs/intelligent_audio_test` 也未安装 ruff / flake8 / mypy / pyright / bandit / pip-audit（均如实记录，未装包/改环境）。
- `pip check`：3 条既有依赖冲突（`aliyun-python-sdk-core` 要求 jmespath<1.0.0、`eventlet` 要求 greenlet<3.4、`numba` 要求 numpy<2.5）。
- 自写 AST 替代扫描（`tests/security/static_scan.py`，2919 个跟踪 .py）：
  - `eval`/`exec` 0；yaml 不安全反序列化 0；pickle/marshal 反序列化 0；`verify=False` 0；生产代码动态 SQL f-string 0；`shell=True` 1（仅测试用例 `tests/agent_mcp/test_platform_skill_package.py:233`）。
  - 硬编码密钥类命中 4 条均为误报/占位（枚举常量、迁移脚本里的本地默认数据库口令字面量、系统选项 key 名）；未发现私钥、云 AK/SK、模型服务 API Key 等真实密钥入库；`git ls-files` 无 `.env`（仅 4 个 `*.example`）。
- 配置类风险（见 SEC-12）：`docker/docker-compose.yml` 与 `docker/docker-compose.prod.yml` 对 DB 密码 / `JWT_SECRET` / dev 默认弱口令给公开缺省值；`docker/make_prod_env.py:120` 生成 `AUTH_MODE=dev` 与 dev 默认弱口令管理员；`docker/.env.prod.example` 含默认 DB 密码。
- 供应链替代：未能运行 pip-audit；建议后续在 CI 安装并配置 wheel 锁文件（当前 `requirements.txt` 多为 `>=` 无上界，除 SQLAlchemy 外未锁定）。

### 2. 前端（`frontend-react`）
- 无 eslint / oxlint 配置与依赖（`package.json` 无相关 devDependency，node_modules 也无 `.bin`），未运行。
- `pnpm typecheck`：直接跑因缺少生成的 `routeTree.gen.ts` 报 70 条错误（含大量路由类型级联）；先 `pnpm build` 生成后 `tsc -b` **0 error**（与既有基线「先 build」口径一致）。
- `pnpm build`：成功；`dist` 8.7 MB，总产物体积 **8535.6 kB / 2734.6 kB（gzip）**，最大单块 `async/2.*.js` **2074.2 kB**；**无 `.map` 文件、无 sourceMappingURL**；产物内未检出默认密钥/口令。
- `pnpm audit`：默认 npmmirror 无 audit 端点（`ERR_PNPM_AUDIT_ENDPOINT_NOT_EXISTS`）；改用 `--registry=https://registry.npmjs.org` 成功：**49 advisories / 3 critical + 12 high + 24 moderate + 10 low**（728 依赖）。
  - 直接生产依赖相关：`dompurify@3.4.13`（HIGH SAFE_FOR_TEMPLATES 绕过等，修复 >=3.5.0；多个 LOW 修复 3.4.16/3.4.17，**前端 markdown/HTML 渲染直接使用 DOMPurify**）、`katex@0.17.0`（LOW 原型链污染，修复 >=0.18.2）、`ws`（经 `socket.io-client`，HIGH DoS，修复 >=8.23.0）。
  - 构建/CLI 链相关（未进浏览器产物）：`shadcn` 传递链上 `zod`/`body-parser`/`undici`/`systeminformation`/`cross-spawn`（critical）/`vite`（critical，仅 dev server）。
  - `minimist@0.0.5`（CRITICAL，经 `@visactor/vchart → vdataset → geojson-dissolve`）。
- i18n：`frontend-react/AGENTS.md:26,86` 明确全中文硬编码、无 i18n 框架/键/翻译文件；因此 i18n 键值对齐检查 N/A，硬编码文案为既定契约，非缺陷。

### 3. 仓库卫生
- 未提交真实 `.env`/私钥/云凭据；`.env.example`、`docker/.env*.example` 含开发缺省凭据与占位密钥（仅示例，但建议改为占位符并强制启动校验）。
- 前端 nginx 未下发 `X-Content-Type-Options` / `X-Frame-Options` / CSP（SEC-10）；网关也未下发同类安全头。

---

## 二、现有安全相关用例结果

- `pytest tests/unit/auth tests/unit/gateway tests/agent_mcp tests/agent_sandbox -q`：**1150 passed, 19 skipped, 1 failed**（376s）。
  - 唯一失败 `tests/unit/gateway/test_int297_pagination_envelope.py::TestLogRepoEnvelope::test_list_logs_envelope`：`total 4 != 3`，为共享/残留日志行污染（既有环境噪声，非本次安全回归）。
- `scripts/sandbox_gate.py --tier t1 --json`：**PASS**，121 passed，无遗留容器；`--tier t2` 预检失败 `T2_RUNTIME_UNAVAILABLE`（docker 未注册 runsc，现有 runc/nvidia/io.containerd.runc.v2，符合本机预期）。
- `scripts/run_agent_eval.py --sandbox-tier t1`：五层全跑，**4/5 PASS**（e2e/skill/sandbox/recovery）；`compaction` FAIL（成功率差 76.47 点 > 5；baseline run_failures=52/68、compressed=0/68），同时有 `AGENT_SANDBOX_RUNNER_URL 未配置` 警告，疑似评测底座/环境问题，非安全项，建议负责任人复核。

---

## 三、黑盒攻击面测试矩阵（接口 × 负向类别）

| 攻击域 | 覆盖接口/载荷 | 结果 |
| --- | --- | --- |
| 未认证访问 | `/auth/me|users|roles`、tasks/testcases/audios/devices/reports/definitions/logs/agent/*/option/* 等 16 个接口 | **通过**：全部 401；`/system/health` 公开 200 |
| 伪造/篡改 Token | `alg:none`、错误签名、过期 exp、篡改真实 JWT payload、空 Bearer | **通过**：全部 401 |
| 身份头伪造 | 无 token / guest token + `X-User-Id`、`X-User-Is-Admin`、`X-Username`、`X-Tenant-Id` | **通过**：401 / 403；`/me` 仍为 guest 身份且无 `*` |
| 账号枚举 | 不存在用户 vs 错误密码 | **通过**：均 401，detail/code 一致 |
| RBAC 纵向 | guest/tester/device 访问 admin-only 用户/角色/供应商管理；guest 业务接口；device 算法写；tester 任务/日志/Skill | **通过**：越权均 403，合法均 200 |
| IDOR 横向 | tester_a 私有 testcase 被 tester_b/guest/device 读取/修改/删除、列表检索；access-token 跨用户读写删 | **通过**：读取 404/403，写删被拒，列表不泄漏；access token 跨用户 404，删除后 401 |
| 会话吊销 | logout 后旧 JWT、改密后旧 JWT、改密后 `/auth/refresh` | **失败**：旧 JWT 仍 200，且可继续续期（SEC-01/02） |
| Cookie 属性 | 登录/刷新响应 | **N/A**：全链路 Bearer + localStorage，无 Set-Cookie（HttpOnly/SameSite/Secure 不适用） |
| OAuth/OIDC | 开放重定向 `redirect_uri=https://evil.example`、PKCE `plain` 参数、篡改/`alg:none` state、state 重放、未知提供方、bind ticket 跨账号重放 | 通过：固定回调地址、忽略外部 redirect_uri 与 PKCE 参数（未实现 PKCE）、非法 state 拒绝、bind ticket 二账号绑定被拒；**失败**：state 可重放（SEC-03） |
| OAuth Discovery / SSRF | `POST /auth/oauth/admin/discovery` 指向 `127.0.0.1:5000/health` | **失败**：返回网关自身健康数据（SEC-04） |
| Webhook/HMAC/内部桥接 | 媒体下载缺失/篡改/换路径 token、`/audios/download` 穿越、`/api/internal/eval-config`、MCP 工具调用 | 通过：token 篡改/换路径 401、穿越 403、内部端点无/错 token 403、MCP 越权工具返回 isError；**缺陷**：签名 token 指向不存在对象 500（SEC-05） |
| 注入/输入滥用 | XSS（`<script>`/`<img onerror>`）存储与媒体类型、SQLi `' OR 1=1--`、非法 UUID/负数/超长 ID、畸形 JSON、畸形导入文件、路径穿越 | 通过：JSON 响应 + React 转义/DOMPurify 管线、参数化查询、9 类畸形输入均 4xx、导入畸形文件 400、下载穿越 403；**失败**：`email`/`username` 非字符串 → 500（SEC-06）、`url-import` SSRF（SEC-07）、上传 `relative_path` 任意路径写（SEC-08）、非法 `group_id` 建用例 201（SEC-11） |
| 多端/直连隔离 | 15009/15001/15006/15007/15004 直连 `/api/v1/*` | 通过：业务路由 404，仅 `/health`、`/openapi.json`（后者匿名暴露 schema，观察项） |

---

## 四、确认的安全问题清单

> 严重度：P0 严重 / P1 高 / P2 中 / P3 低。复现均可按 `tests/security` 对应用例执行。

| 编号 | 严重度 | 问题 | 复现/现象 | 期望 | 位置 |
| --- | --- | --- | --- | --- | --- |
| SEC-01 | P2 | 登出未吊销 JWT | 登录→`POST /auth/logout`→旧 token 访问 `/auth/me`、`/testcases` 仍 200；`/auth/refresh` 仍可换取新 token | 登出后旧 token 401 | `api_gateway/routes/auth_bp.py:195`、`token_service.py:38` |
| SEC-02 | P2 | 改密不吊销旧会话且可无限续期 | 改密成功后旧 token `/auth/me` 200、`/auth/refresh` 200 返回新 24h token；响应 notice 自述「旧令牌最长 24h 内仍有效（JWT 无黑名单）」 | 改密后旧 token 立即失效 | `user_management_service.py:397`、`token_service.py:44` |
| SEC-03 | P2 | OAuth state 可重放 | 同一 state+code 连续回调两次，本地 IdP 桩 token 端点被请求 2 次（state 的 nonce 仅生成未存储校验） | state 一次性消费/重放拒绝 | `oauth_provider_service.py:351-382` |
| SEC-04 | P2 | OAuth Discovery SSRF（管理员） | `POST /api/v1/auth/oauth/admin/discovery {"well_known_url":"http://127.0.0.1:5000/health"}` 返回网关 `{"status":"ok",...}` | 拒绝私有/回环地址或做目标白名单 | `oauth_provider_service.py:329` |
| SEC-05 | P3 | 不存在对象返回 500 | `stream-by-path?path=<不存在>.wav` 得签名 URL，下载该 URL 返回 500「读取音频失败」 | 404 | `audio_query_service.py:430-432` |
| SEC-06 | P2 | 类型混淆触发未捕获异常 500 | `PUT /auth/self {"email":{"x":1}}`→500；`POST /auth/users {"username":123,...}`→500（`email:123`、`role_id:"abc"` 同） | 400/422 | `auth_service.py:189`、`user_management_service.py:268,279` |
| SEC-07 | P2 | URL 导入 SSRF（tester 可用） | `POST /audios/url-import {"url":"http://api_gateway:5000/api/v1/nope","algorithm_type":"voice_llm"}` 返回「下载失败，状态码: 401」；`http://127.0.0.1:50052/` 返回 gRPC 原始字节错误，证明可打内网 | 校验 scheme/解析 IP，禁止内网/元数据地址并限制重定向 | `url_import_mixin.py:64`、`api_gateway/schemas/audio.py:220` |
| SEC-08 | P1 | 上传 `relative_path` 路径穿越/任意文件写 | `upload/register` 传 `relative_path:"/tmp/qa_sec_pytest_<x>.wav"`（`files` 为 `List[Dict]` 无校验），上传有效 wav 分片，`upload/merge` 返回 200，`os.path.join(base, relative_path)` 绝对路径逃逸基目录，音频名变为目标文件 basename | 拒绝绝对路径/`..`，强制落在音频存储目录内 | `transcoding_service.py:314-337`（:319）、`api_gateway/schemas/audio.py:120` |
| SEC-09 | P2 | CORS 配置过宽 | `allow_origins=["*"]` + `allow_credentials=True`；带 `Origin: https://evil.example` 的已认证请求返回 `Access-Control-Allow-Origin: https://evil.example` 与 `Allow-Credentials: true` | 显式来源白名单，禁止 `*`+credentials | `api_gateway/app.py:100-104` |
| SEC-10 | P3 | 前端缺少安全响应头 | 15173 响应无 `X-Content-Type-Options`、`X-Frame-Options`、CSP、Referrer-Policy（网关亦无） | 下发 nosniff / CSP / frame-ancestors | `docker/nginx-frontend.conf`、`docker/nginx-frontend.conf.template` |
| SEC-11 | P3 | 非法 `group_id` 被接受 | `POST /testcases {"name":"x","algorithm_type":"voice_llm","group_id":"not-a-uuid"}`→201 建出用例（无合法分组） | 400/422 | `api_gateway/application/services/testcase/` |
| SEC-12 | P2 | 生产配置默认 fail-open | `docker-compose.prod.yml:59-60`：`AUTH_MODE` 缺省 `dev`、`JWT_SECRET` 缺省已公开 dev 值；`make_prod_env.py:120,125` 生成 `.env` 写入 `AUTH_MODE=dev` 与 dev 默认弱口令管理员；`docker-compose.yml` 多处 DB 密码缺省 | 生产 compose 无安全缺省，缺失即拒绝启动（fail-closed） | `docker/docker-compose.prod.yml:59-60`、`docker/make_prod_env.py:120,125` |
| SEC-13 | P2 | 前端净化/渲染依赖过旧 | `pnpm audit`：`dompurify@3.4.13` 命中 HIGH（SAFE_FOR_TEMPLATES 绕过，>=3.5.0 修复）+ 多个 LOW（3.4.16/3.4.17 修复，其中含 DOM XSS）；`katex@0.17.0` <0.18.2；`ws` via socket.io-client HIGH；另 `minimist`/`cross-spawn`/`vite` critical 多在构建/CLI 传递链 | 升级 DOMPurify ≥3.5.0、KaTeX ≥0.18.2、ws ≥8.23.0，锁定/审计传递链 | `frontend-react/package.json:28,31,41` |

### 观察项（未单列为缺陷）
- 登录无失败次数限流/锁定：仅存在系统选项 `security.rate_limit`（`api_gateway/domain/entities/system_option.py:42`），代码未消费；密码经 RSA-OAEP 传输但可被暴力尝试。
- guest 可创建/管理自己的 Agent 供应商与调用受限工具前的 REST 均二次鉴权（`agent_provider_bp.py:1-10` 注释说明按 owner 隔离是有意设计，但与 `docs/RBAC权限划分.md:264,438` 写 `agent:provider:manage` 口径不一致）。
- `/docs`、`/redoc`、`/openapi.json` 在 `PUBLIC_PATHS` 公开（`middleware.py:134-136`），匿名可得完整 411 条接口 schema（P3 信息暴露）。
- 上传 `upload/init` 接受 `.exe` 文件名、`file_size=-1`/`1e15` 等（仅建任务，不落文件；merge 端会校验音频内容，风险低）。
- 密码最短长度默认 6（`AUTH_PASSWORD_MIN_LENGTH`），偏弱。

---

## 五、未覆盖项与建议
1. **未做**：T2/runsc 逃逸真机（本机无 runsc）；真实 IdP OAuth 端到端（用本地桩验证 state/redirect/PKCE 行为）；真实 ZIP 炸弹与超大文件上传（DoS 限制）；webhook 类端点（网关无对外 webhook，仅媒体 HMAC/内部 token/transfer_agent gRPC，后者未暴露未黑盒测）；多租户跨端全接口矩阵（仅抽样 agent/用户/资源）；前端浏览器级 XSS 执行验证（仅验证后端 JSON 与 DOMPurify 版本/用法）。
2. **建议**：优先修复 SEC-08（任意文件写，P1）、SEC-07/SEC-04（SSRF）、SEC-01/02（令牌吊销/refresh 校验密码版本或 jti 黑名单 + 改密吊销）、SEC-06（输入类型校验统一 422）、SEC-09 CORS；升级 DOMPurify/KaTeX/ws 并补 CI 依赖审计与 ruff/bandit/typecheck 门禁；生产 compose 改 fail-closed 并强制 `AUTH_MODE=prod` + 随机 JWT 密钥；补登录失败限流；网关/前端加统一安全响应头。
3. 复跑注意：`tests/security` 用例每次会创建 `qa_sec_` 前缀账号并在结束软删；SEC-08 会完成一次小 wav 上传并软删音频记录，共享栈注意清理 `deleted=true` 行。

---

## 六、清理情况
- 自建用户（含 OAuth 桩用户）已全部经管理员接口删除（`users` 中 `qa_sec%` 均 `status=deleted`）。
- 自建分组/用例已删除并 purge；OAuth 测试提供方已删除；Agent 供应商已删除。
- 音频/上传文件/分块/上传任务归属行已通过 psql 硬删；活动残留计数为 0。
