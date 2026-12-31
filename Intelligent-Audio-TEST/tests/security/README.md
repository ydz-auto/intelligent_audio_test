# 安全黑盒与静态回归（V10.11.2 本地隔离 Docker 栈）

仅访问本机**隔离测试栈**（库 `intelligent_audio_test_test`）；共享业务库
`intelligent_audio_test` **永不豁免**（INT-246 红线，`stack_guard` 强制）。测试自建
`qa_sec_` 前缀账号/分组/用例并在 teardown 自动清理；**不打印**任何明文密码、Token、Cookie。

## 运行（先起隔离栈，再跑套件）

```bash
# 1) 起指向隔离测试库 intelligent_audio_test_test 的栈（不要对默认共享业务库主栈运行）
#    方式 A（默认入口，HTTP 均在 15000 段）：
python stack.py up --test-db --no-host
#    方式 B（端口偏移隔离栈，可与其他栈并行；项目名须满足 [a-z0-9][a-z0-9-]*）：
#      python docker/run_stack_iso.py up --name qa-sec-iso --offset 2400 --auth-mode dev
#      （offset=2400 时宿主端口：网关 7400 / 前端 10480 / auth 7409 / task 7401 ...）
#    可选：若希望 Agent 与内部 eval-config 的细粒度断言完整生效，起栈前导出
#      AGENT_ENABLED=true 与 local 随机 INTERNAL_EVAL_CONFIG_TOKEN；
#      未启用时：AGENT_DISABLED 触发 RBAC 用例显式判定通过（不 skip，也不视为放行）；
#      未配置 token 时仅 /api/internal/eval-config 用例因 503 fail-closed 显式 skip。
#    确认 /health 返回 "database": "intelligent_audio_test_test"：
curl -s http://localhost:15000/health

# 2) 指向隔离栈并运行黑盒回归（约 15~90s；凭据只走环境变量，仓库不落明文口令）
#   方式 A（网关 15000）：SEC_GATEWAY/SEC_FRONTEND/SEC_AUTH_DIRECT 用默认值即可
export SEC_GATEWAY=http://localhost:7400        # 方式 B 示例
export SEC_FRONTEND=http://localhost:10480
export SEC_AUTH_DIRECT=http://localhost:7409
#   SEC_ADMIN_USER      默认 admin（本地 dev 隔离栈引导账号，见 docker/.env 的 DEV_DEFAULT_USERNAME）
#   SEC_ADMIN_PASSWORD  必填（本地 dev 栈引导口令，见 docker/.env 的 DEV_DEFAULT_PASSWORD）
export SEC_ADMIN_PASSWORD=...
D:/00_env/conda_envs/intelligent_audio_test/python.exe -m pytest tests/security -q --timeout=120

# 3) 测完清理隔离栈（方式 B）
python docker/run_stack_iso.py down --name qa-sec-iso -v --yes

# 可选：补充静态扫描
D:/00_env/conda_envs/intelligent_audio_test/python.exe tests/security/static_scan.py
```

环境变量：`SEC_GATEWAY`（默认 http://localhost:15000）、`SEC_FRONTEND`（15173）、
`SEC_AUTH_DIRECT`（15009）；高负载共享机可设 `SEC_TIMEOUT`（默认 20 秒）。
`SEC_ISO_PROJECT` 可显式指定隔离栈 compose project（默认按网关宿主端口映射
`:{port}->5000` 自动反查，兼容 `stack.py --test-db` 与 `run_stack_iso.py` 两种入口）。
管理员凭据仅从 `SEC_ADMIN_USER` / `SEC_ADMIN_PASSWORD` 读取；本地 dev 栈默认引导账号与口令
在 `docker/.env`（`DEV_DEFAULT_USERNAME` / `DEV_DEFAULT_PASSWORD`），运行者按本地环境 export
即可，仓库与测试文件不保存任何明文口令/Token/Cookie。测试临时用户口令由
`secrets.token_urlsafe` 运行时生成，teardown 软删账号。

### 目标栈安全护栏（唯一实现：`tests/security/stack_guard.py`）

套件会创建/软删 `qa_sec_` 账号、分组、用例，SEC-08 还会驱动 audio_service 在容器
`/tmp` 写文件，因此 `stack` fixture 强制：

1. `/health.database` 必须是 `intelligent_audio_test_test`（`stack.py --test-db` 或
   `run_stack_iso.py` 起的隔离栈）。默认 `localhost:15000` 若仍是共享业务库主栈
   （`intelligent_audio_test`），直接 `pytest.fail` 并提示先起隔离栈；
   **共享库永不豁免**：`SEC_ALLOW_SHARED_STACK` 已废止，即使设置也不会放行共享库（INT-246）；
2. `SEC_GATEWAY` / `SEC_FRONTEND` / `SEC_AUTH_DIRECT` 必须是 http/https 回环地址
   （仅限回环地址：localhost / localhost.localdomain / 127.0.0.0/8 / ::1）；确需对远端**隔离**栈运行时显式设置
   `SEC_ALLOW_NON_LOCAL_HOST=1`（旧名 `SEC_ALLOW_NON_LOOPBACK` 不再生效），数据库隔离校验仍生效。
3. 护栏单测：`pytest tests/unit/auth/test_security_sec_fixes.py::TestSecurityStackGuard -q`。

## 结果口径

- 通过用例锁住当前安全契约（认证/JWT、RBAC/IDOR、OAuth/PKCE/state、HMAC/内部桥接、
  SSRF/路径穿越/上传、CORS/安全响应头、直连端口无业务路由等）。
- 修复前基线为 28 passed / 14 xfailed；HEAD `94f45aa49` 已合入 SEC-01~12 后端修复、
  安全套件适配（SEC-08 在 `upload/register` 入口拒绝绝对路径）以及 SEC-13 前端依赖升级
  （`f99c00c36`：`dompurify@3.5.2` / `katex@0.19.5`）。本分支已移除
  全部 xfail 并转为普通通过断言；当前预期：**42 passed, 0 xfailed**。若隔离栈未开
  `AGENT_ENABLED=true`，RBAC 用例对 `503 AGENT_DISABLED` 做显式判定通过（不 skip，
  也不视为放行）；仅当未配置 `INTERNAL_EVAL_CONFIG_TOKEN` 时，`/api/internal/eval-config`
  用例因 503 fail-closed 无从校验 401/403 而显式 skip。

### 残留已知问题

无。SEC-01~13 均已在 HEAD `94f45aa49` 修复，对应缺陷描述与「失败/待修」状态已从本文档
移除；回归证据见 `test_blackbox_security.py` 与 `test_static_hygiene.py` 普通断言。

## 清理与平台说明

- **SEC-08 自动清理**：用例目标为 audio_service **Linux 容器**内
  `/tmp/qa_sec_pytest_<8hex>.wav`（Windows 原生运行时 `"/tmp/..."` 会落到当前盘符根目录，
  如 `C:\tmp\...`，与容器内 `/tmp` 不同源）。teardown 自动：API 软删音频（顺带清存储对象）→
  经隔离栈 `postgres` 容器硬删该音频及 `upload_chunks/upload_files/upload_tasks` 行（失败会
  输出告警，不静默）→ `docker exec <project>-audio_service-1 rm -f <目标文件>` 并尝试删除宿主
  同名文件。无 Docker CLI 或自动清理失败时可手动兜底（仅隔离库）：
  `docker exec <project>-postgres-1 psql -U intelligent_audio_test -d intelligent_audio_test_test -c "DELETE FROM audios WHERE name LIKE '%qa_sec_pytest_%';"`、
  `docker exec <project>-audio_service-1 rm -f /tmp/qa_sec_pytest_*.wav`。
- **OAuth 桩**：`_StubIdP` 默认绑定 `127.0.0.1:0`，使用本轮唯一 `qa_sec_<ts>` 前缀并在
  teardown 删除自动创建的用户；Docker Desktop（Windows/macOS）的 host.docker.internal 可回流
  宿主回环；Linux Docker 的 host-gateway 为网桥 IP、连不到 `127.0.0.1`，需设置
  `SEC_STUB_BIND_HOST=<host-gateway 地址或 0.0.0.0>`，连不通时用例显式 skip。
