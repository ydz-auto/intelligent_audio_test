# 安全黑盒与静态回归（V10.11.2 本地 Docker 测试栈）

仅访问 localhost（网关 15000、前端 15173、各服务直连端口 15001/15004/15006/15007/15009）。
测试自建 `qa_sec_` 前缀账号/分组/用例并在 teardown 清理；**不打印**任何明文密码、Token、Cookie。

## 运行

```bash
# 1) 先起指向隔离测试库 intelligent_audio_test_test 的栈（必须；不要对默认共享业务库主栈运行）
#    --no-host 只起 Docker 栈即可跑安全黑盒（不启宿主 e2e/audio/device）
python stack.py up --test-db --no-host
# 确认 /health 返回 "database": "intelligent_audio_test_test"（stack fixture 会强校验，不满足直接 fail）
curl -s http://localhost:15000/health

# 2) 黑盒安全回归（约 15s；栈不可用或未设置凭据时自动 skip）
# 凭据只走环境变量，仓库不落明文口令：
#   SEC_ADMIN_USER      默认 admin（本地 dev 栈引导账号，见 docker/.env 的 DEV_DEFAULT_USERNAME）
#   SEC_ADMIN_PASSWORD  必填（本地 dev 栈引导口令，见 docker/.env 的 DEV_DEFAULT_PASSWORD）
export SEC_ADMIN_PASSWORD=...   # 本地隔离栈默认引导口令
D:/00_env/conda_envs/intelligent_audio_test/python.exe -m pytest tests/security -q --timeout=120

# 替代静态扫描（仓库未安装 ruff/bandit/mypy 时）
D:/00_env/conda_envs/intelligent_audio_test/python.exe tests/security/static_scan.py
```

环境变量：`SEC_GATEWAY`（默认 http://localhost:15000）、`SEC_FRONTEND`（15173）、
`SEC_AUTH_DIRECT`（15009）。
管理员凭据仅从 `SEC_ADMIN_USER`（默认 admin）/ `SEC_ADMIN_PASSWORD` 读取；本地 dev 栈
的默认引导账号与口令定义在 `docker/.env`（`DEV_DEFAULT_USERNAME` / `DEV_DEFAULT_PASSWORD`），
运行者按本地环境 export 即可，仓库与测试文件不保存任何明文口令/Token/Cookie。
测试临时用户的口令由 `secrets.token_urlsafe` 运行时生成，测试结束即软删账号。

### 目标栈安全护栏（stack fixture）

套件会创建/软删 `qa_sec_` 账号、分组、用例，SEC-08 还会驱动 audio_service 在容器
`/tmp` 写文件，因此 `stack` fixture 强制：

1. `/health` 返回的 `database` 必须是 `intelligent_audio_test_test`（`--test-db`
   隔离栈）。默认 `localhost:15000` 若仍是方案乙共享业务库主栈（`intelligent_audio_test`），
   直接 `pytest.fail` 并提示先起 `--test-db` 隔离栈；
2. `SEC_GATEWAY` / `SEC_FRONTEND` / `SEC_AUTH_DIRECT` 必须是回环地址
   （localhost / 127.0.0.0/8 / ::1）；
3. 以下风险开关仅用于明确知情场景，正常回归不要设置：
   - `SEC_ALLOW_SHARED_STACK=1`：放行非隔离库；**会写入/软删共享业务库的 qa_sec 账号、
     分组和用例，并向目标 audio_service 容器写文件**，勿对生产/共享业务栈使用；
   - `SEC_ALLOW_NON_LOOPBACK=1`：放行非回环目标（例如远端隔离栈），数据库隔离校验仍生效。

## 结果口径

- 通过的用例锁住当前安全契约（未认证 401、伪造 JWT 401、RBAC 403、IDOR 404、
  HMAC/内部 token 失败关闭、路径穿越 403、畸形输入 4xx、直连端口无业务路由等）。
- 已知缺陷以 `@pytest.mark.xfail(strict=True)` 锁定：修复后 XPASS 会失败，提示同步更新
  缺陷单与用例。修复前基线：**28 passed, 14 xfailed**；修复分支
  `ydz-auto/fix-security-sec01-12` 已移除 SEC-01~12 的 xfail 标记并修复对应服务端问题，
  当前预期：**41 passed, 1 xfailed**（仅剩 SEC-13 前端依赖升级，不在本次后端范围）。
- 高负载共享机上可设 `SEC_TIMEOUT`（默认 20 秒）放宽黑盒请求超时。

| 编号 | 缺陷 | 位置 |
| --- | --- | --- |
| SEC-01 | 登出后旧 JWT 仍有效（无黑名单/吊销） | `api_gateway/routes/auth_bp.py:195`、`api_gateway/application/services/auth/token_service.py:38` |
| SEC-02 | 改密后旧 JWT 仍有效且可继续 `/auth/refresh` 续期 | `api_gateway/application/services/auth/user_management_service.py:397`、`token_service.py:44` |
| SEC-03 | OAuth state 为无状态 JWT，无一次性消费，同一 state/code 可重放触发换 token | `api_gateway/application/services/auth/oauth_provider_service.py:351` |
| SEC-04 | OAuth discovery 接受任意 URL（含 127.0.0.1/内网），SSRF | `api_gateway/application/services/auth/oauth_provider_service.py:329` |
| SEC-05 | 签名媒体 token 指向不存在对象返回 500（应 404） | `api_gateway/application/services/audio/audio_query_service.py:430` |
| SEC-06 | 类型混淆字段（`email`/`username` 非字符串）触发 AttributeError → HTTP 500 | `auth_service.py:189`、`user_management_service.py:268` |
| SEC-07 | `POST /audios/url-import` 未校验 URL，可访问内网服务（SSRF） | `audio_service/application/services/audio_upload/url_import_mixin.py:64` |
| SEC-08 | 上传 `register/merge` 的 `relative_path` 未限制，绝对路径/`..` 可越出音频存储目录写文件 | `audio_service/application/services/audio_upload/transcoding_service.py:319` |
| SEC-09 | CORS `allow_origins=["*"]` + `allow_credentials=True` 反射任意 Origin | `api_gateway/app.py:100` |
| SEC-10 | 前端 nginx 缺失 `X-Content-Type-Options` / `X-Frame-Options` / CSP | `docker/nginx-frontend.conf` |
| SEC-11 | 非法 `group_id` 被接受并创建出无合法分组的用例 | `api_gateway/application/services/testcase/` |
| SEC-12 | 生产 compose 默认回落 dev `AUTH_MODE` 与已公开 `JWT_SECRET`；`make_prod_env.py` 生成 dev 默认弱口令管理员 | `docker/docker-compose.prod.yml:59`、`docker/make_prod_env.py:120` |
| SEC-13 | 前端 DOMPurify 3.4.13 / KaTeX 0.17.0 存在已知 XSS 相关公告 | `frontend-react/package.json:28` |
| 观察项 | 登录无失败次数限流/锁定（仅存在未使用的 `security.rate_limit` 系统选项）；guest 可自建个人 Agent 供应商（与 RBAC 文档 `agent:provider:manage` 口径不一致，代码注释说明为按 owner 隔离的有意设计）；`/docs`、`/redoc`、`/openapi.json` 匿名可访问 | 见报告 |

> 注：SEC-08 用例会执行一次完整上传合并（写 `/tmp/qa_sec_pytest_*.wav` 后由转码流程移走），
> 并通过 API 软删音频记录；如在共享栈反复跑，注意残留的 `deleted=true` 音频行。
