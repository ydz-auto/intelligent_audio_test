---
name: iat-deploy
description: >-
  智能音频测试平台（V9.7.31 / Intelligent-Audio-TEST）部署与发布运行手册。覆盖两套隔离方案：
  方案甲=原方案全云生产栈（compose 项目 intelligent-audio-test，网关 :15000，执行机经
  10.0.0.9:50051-50053 反向隧道接入，必须保持原样可部署）；
  方案乙=当前方案（本机 Docker 主栈 + 云端薄壳：云端仅 frontend :8080 与 eval_server :8888，
  隧道 18888/18889 正向 + 172.18.0.1:5700/6379 反向，COS 下载经云端 CONNECT 代理，
  音频播放经云端只读流代理 18990 + Caddy /media，本地持久缓存挂载 D:/00_static/static）。
  含构建→备份→发布→验证→回滚全流程与故障速查。
  触发词：部署、发版、上线、回滚、生产环境、15000、5700、18888、18889、执行机、反向隧道、
  ssh_tunnels、ssh_tunnels_local、隧道断了、COS 下载、音频播放、流代理、18990、/media、
  本地缓存、audio-cache、gRPC 不通、容器 unhealthy、compose、host_onestart、一键启动、
  IAT_DEPLOY_SCHEME、直连、隧道回退、隧道分组、独立 ssh 进程、
  iat-deploy、10.0.0.9、50051/50052/50053。
  不适用：业务功能开发、接口字段查询（platform-reference）、日志检索（log-diagnostics）。
version: 1.3.0
---

# iat-deploy

智能音频测试平台的部署单一入口。先判断当前是哪种形态（本地预览 / 生产 / 执行机），
再按对应章节执行；任何跨机器操作都先读 §1 安全红线。

## 0. 拓扑与链路（两套方案并存，互不影响）

平台有两套**互相隔离**的部署方案，按机器区分，同一台机器只选其一；脚本与默认值不得互相污染。

| 方案 | 位置 | 组成 | 约束 |
|---|---|---|---|
| 甲：原方案（全云） | 另一台执行机 + 腾讯云 | 云端 compose 起全部业务 + 前端，执行机经反向隧道接入 | **必须保持原样可部署**；脚本与默认值零改动 |
| 乙：当前方案（本地主栈 + 云端薄壳） | 当前开发机 + 腾讯云 | 本地 Docker 起全部业务，云端只留 frontend 与 eval_server | 当前在用的形态；用独立的 `*_local` 脚本与本机 `docker/.env` |

### 0.1 方案甲：原方案（全云，保持原样）

```
云服务器 106.54.49.79 (ubuntu@, 腾讯云, VPC 内网 10.0.0.9)
  ├─ 部署根 <DEPLOY_ROOT>=~/iat-deploy；compose 运行目录 ~/iat-deploy/compose
  │    ├─ .env                    # 由 docker/make_prod_env.py 生成，600 权限
  │    └─ aws-config/config       # COS S3 兼容配置（virtual-hosted style）
  ├─ 对外：api_gateway :15000 / frontend :8080 / 演示前端 :15173 :16173
  ├─ infra：postgres :5432 / redis :6379 / rustfs :9000
  ├─ 业务 HTTP：task 15001、api_test 15003、evaluation 15004、report 15006、
  │             algorithm 15007、auth 15009、transfer_agent 15010
  ├─ 宿主发布 gRPC：53061 / 53067 / 53068 / 53069 / 53091
  ├─ audio_service 数据面容器 :50052（localhost 发布，供执行机经 -L 53052 访问）
  ├─ eval_server :8888  →  ASR http://100.103.97.108:10095（Tailscale）
  └─ 对象存储：cos.ap-shanghai.myqcloud.com，bucket xiaoyi-voice-*，
               prefix test/intelligent_audio_test

执行机 blue（Windows 宿主，声卡 / USB / ADB / hdc）
  ├─ e2e_test_service  :5002 HTTP + :50051 gRPC
  ├─ audio_agent       :50052 gRPC（AUDIO_ROLE=agent，PyAudio / WASAPI 真声卡，无 DB/COS）
  └─ device_service    :50053 gRPC（adb / hdc / 串口）
```

两条 SSH 链路，方向不能搞反：

| 方向 | 命令形态 | 用途 |
|---|---|---|
| 服务器 → 执行机（反向 `-R`） | `ssh -R 10.0.0.9:50051:127.0.0.1:50051 ... ubuntu@106.54.49.79` | 服务器容器按 `EXECUTOR_HOST=10.0.0.9` 调执行机 gRPC。`10.0.0.9` 是**服务器 VPC 内网地址**，由 sshd 监听后经隧道落回执行机；sshd 必须 `GatewayPorts clientspecified` |
| 本地开发机 → 服务器（正向 `-L`） | `ssh -L 5433:127.0.0.1:5432 -L 6379:... ubuntu@106.54.49.79` | 本地只跑硬件三件套时，用服务器数据面（PG/Redis/gRPC 网关） |

反向隧道的另一种绑定：`-R 172.18.0.1:50052/50053`（绑定服务器 docker 网桥网关），
适用于容器直连 `172.18.0.1` 的场景；两套绑定不要同时占用同一端口。

方案甲的仓库资产（**禁止改动**，保留给原机器）：

- `ssh_tunnels.ps1`：正/反向隧道 start/stop/status（`-L 53052/53000`，
  `-R 10.0.0.9:50051-50053`）。**一字不改**；`host_onestart.py` 在方案甲回退隧道时
  只读解析它并把转发拆成 4 组独立 ssh 进程（见 §4.6），不再调用它的 start/stop。
- `ssh_tunnels_watchdog.ps1`：每 20s 探测本地 `5433`，断了自动重启隧道（仅随旧版
  单进程脚本使用；不要与 `host_onestart.py` 分组隧道同时跑）。
- `scripts/host_services/ssh_tunnel.ps1`：登录自启的隧道（`-L 15432/16379/15443/15361/15052` +
  `-R 172.18.0.1:50052/50053`），**文件必须保持 ASCII**（PowerShell 5.1 按 ANSI 读非 BOM 文件）。
- `scripts/host_services/autostart.ps1`：方案甲的登录自启（隧道 + `stack.py up --no-docker`）。
  **红线资产保持原样**；方案甲执行机放行共享库改在 `logs/host_services/remote.env` 写
  `IAT_ALLOW_SHARED_DB=1`（owner B 口径；进程环境同名变量优先于 remote.env）。
- `docker/make_prod_env.py`：服务器生成生产 `.env`（需 `IAT_JWT_SECRET` 与 `~/cos_use/cos.env`）。

### 0.2 方案乙：当前方案（本机 Docker 主栈 + 云端薄壳）

```
云服务器 106.54.49.79（ubuntu@）
  ├─ ~/iat-deploy/compose：compose 项目 intelligent-audio-test
  │    ├─ docker-compose.yml + docker-compose.prod.yml
  │    └─ docker-compose.localmigrate.yml   # 覆盖 eval_server：
  │         REDIS_URL=redis://172.18.0.1:6379/0
  │         PLATFORM_INTERNAL_URL=http://172.18.0.1:5700
  ├─ frontend :8080（nginx 反代 set $api_gateway http://172.18.0.1:5700）
  ├─ eval_server :8888（ASR 仍走 Tailscale）
  ├─ rustfs 容器与旧 compose 文件遗留，但业务已不使用（对象存储统一走云端 COS）
  ├─ systemd iat-cos-proxy 127.0.0.1:18889：CONNECT 代理，仅放行 *.myqcloud.com:443
  └─ systemd iat-cos-stream-proxy 127.0.0.1:18990：音频只读流代理（GET/HEAD + Range/206），
       Caddy `gptlive-media-caddy` 的 `/media` 路由转发到此，浏览器直接从云侧取 COS 内网对象

本机 Windows（当前开发机，Docker 主栈宿主）
  ├─ compose 项目 intelligent-audio-test（docker/.env）：
  │    PG 宿主 5433 / redis 6379 / 网关 5700 / 前端 8080
  │    task 15001、api_test 15003（2 副本）、evaluation 15004、report 15006、
  │    algorithm 15007、auth 15009、audio_service 数据面发布 53052、agent_service
  ├─ 宿主音频持久缓存：D:/00_static/static（audios/ 等），挂载进容器 /app/storage/static
  ├─ 宿主三件套：e2e 5002/50051、audio_agent 50052、device 50053
  └─ 隧道 ssh_tunnels_local.ps1：
       -L 127.0.0.1:18888 → 云端 eval_server 127.0.0.1:8888
       -L 127.0.0.1:18889 → 云端 COS 下载代理 127.0.0.1:18889
       -R 172.18.0.1:5700 → 本机网关 127.0.0.1:5700（云端前端反代目标）
       -R 172.18.0.1:6379 → 本机 Redis 127.0.0.1:6379（云端 eval_server 回写结果）
```

方案乙的 `docker/.env` 关键项（未入库，敏感值不外传）：

| 变量 | 值 | 作用 |
|---|---|---|
| `EVAL_SERVER_URL` / `EVAL_FALLBACK_URLS` | `http://host.docker.internal:18888` | 本地评估服务经隧道用云端 eval_server |
| `OSS_DOWNLOAD_PROXY_URL` | `http://host.docker.internal:18889` | **仅下载**经云端 CONNECT 代理走 COS 内网；上传/HEAD 仍直连 |
| `EXECUTOR_HOST` | `host.docker.internal` | 容器回调本机 e2e |
| `API_TEST_ADVERTISE_HOST` | `host.docker.internal` | 执行机内 api_test 对外通告地址（原方案默认 `10.0.0.9`） |
| `API_TEST_SERVICE_HOST` | `host.docker.internal` | 容器访问宿主 api_test |
| `AUTH_MODE` | 当前 `dev` | 对外暴露前必须改 `prod` 并显式建号 |

方案乙的仓库资产：

- `ssh_tunnels_local.ps1` / `ssh_tunnels_local_watchdog.ps1`：当前机器隧道与守护（探 `18888`）。
  本轮保持脚本原样作为端口解析模板；`host_onestart.py` 在方案乙回退隧道时只读解析它并
  拆成 3 组独立 ssh 进程（reverse/eval/download，见 §4.6），不调用脚本 start/stop；
  旧版脚本/守护仅用于手工单进程运维，不要与 `host_onestart.py` 分组隧道同时跑。
- `scripts/host_services/ssh_tunnel_local.ps1` / `autostart_local.ps1`：当前机器登录自启
  （Startup 的 `IAT-SSHTunnel.vbs`、`IAT-SSHTunnel-Watchdog.vbs`、`IAT-HostServices.vbs`
  与计划任务 `IAT-SSHTunnel-KeepAlive` 均指向 local 版）。
- `migration/cos_downlink_proxy.py`：云端 CONNECT 代理实现；云端安装在
  `/opt/iat-cos-proxy/cos_downlink_proxy.py`，unit `iat-cos-proxy.service`（User=ubuntu，
  Restart=always）。
- `migration/cos_stream_proxy.py` + `install_cos_stream_proxy.sh` + `deploy_cos_stream_proxy.ps1`：
  云端**音频只读流代理**，安装到 `/opt/iat-cos-stream-proxy/cos_stream_proxy.py`，
  unit `iat-cos-stream-proxy.service`（User=ubuntu，Restart=always），监听 `127.0.0.1:18990`；
  安装脚本幂等改 `/etc/gptlive/media-caddy/Caddyfile`（插入 `@iat_audio_stream path /media` →
  `reverse_proxy 127.0.0.1:18990`），`caddy validate` 后重启 `gptlive-media-caddy`。
- `docker/docker-compose.audio-cache.yml`：本机音频持久缓存叠加层（挂载
  `${AUDIO_CACHE_HOST_DIR:-D:/00_static/static}` → `/app/storage/static`，开启读取缓存与上传双写）。
- `docker/docker-compose.executor.yml` / `docker-compose.prod.yml`：`MEDIA_STREAM_PUBLIC_BASE`
  默认空（方案甲零变化）；方案乙在 `docker/.env` 设为 `https://media2.xiaoe.site`。

## 1. 安全红线（逐条遵守）

1. **本地/生产隔离**：本地栈只连本地容器卷。禁止把本地 preview 指向生产 PG/Redis/COS；
   禁止用临时改 `.env` 的方式让本地服务连生产。要本地复现生产，先恢复脱敏 dump，
   再把 `remote.env` 移走、清空本地 Redis、关闭后台同步任务。
   **两套方案互不影响**：方案乙的一切改动只走 `*_local` 脚本与 `docker/.env`；方案甲依赖的
   `ssh_tunnels.ps1`、`ssh_tunnels_watchdog.ps1`、`scripts/host_services/ssh_tunnel.ps1`、
   executor 默认 `API_TEST_ADVERTISE_HOST=10.0.0.9`、`OSS_DOWNLOAD_PROXY_URL` 默认空，
   都不许改（`host_onestart.py` 对两份隧道脚本只读解析，不写入、不修改）；方案乙的 COS 下载必须经云端代理（`18889`），不允许直连公网 COS 绕开内网计费口径；
   音频播放必须走云端流代理（`MEDIA_STREAM_PUBLIC_BASE` → `/media` → `18990`），不得回退经本机隧道。
2. **远程命令必须有界**：SSH 断线后子进程会挂到 PID 1 常驻。所有非平凡远程脚本都用
   `timeout --kill-after=10s <秒>s` 包裹。
3. **Windows PowerShell 传参**：不要直接 `ssh host '多行带引号脚本'`，PowerShell 会吞引号、
   提前展开 `$var`。用单引号 here-string + Base64 管道（见 §3.6）。
4. **生产只做增量重建**：只允许 `docker compose ... up -d --no-deps <服务>`；
   **禁止** `docker compose down` / `down -v`、`docker system prune -a`、删除命名卷，
   也不要停 postgres/redis/rustfs 去“重启一下”。
5. **构建窗口**：`docker/build_stack.py` 只构建不部署，但 Docker 引擎崩溃会导致
   全部容器 `Exited (255)`（现役 :15000/:15173/:16173 一起不可用）。发版放低峰，
   一次只构建变动服务，不与批量测试/前端打包并发。
6. **redis-cli 守卫**：`NOAUTH`/`ERR` 也是退出码 0；把首行当 SCAN 游标会导致
   `docker exec` 死循环打满 CPU。先 `PING` 断言 `PONG`，加 `--raw`，
   每次 SCAN 断言游标是数字，并设置循环上限。密码用 `-e REDISCLI_AUTH` 注入，不要 `-a`。
7. **服务器上 grep 要排除大目录**：跳过 `releases/`、`backups/`、`*.js`，
   否则会扫进压缩产物和 dump。
8. **不要回显密钥**：COS/JWT/主密钥只留在服务器 `.env`（600）或本机 `remote.env`，
   命令输出里不打印、不贴 issue。`logs/host_services/remote.env` 明文保存 COS 密钥，
   确认在 `.gitignore` 内且不随发布包上传。

## 2. 本地环境（四选一）

### A. 全 Docker 预览栈（最接近生产，推荐做发布前验证）

```powershell
# 仓库根；AUTH_MODE 必填（off/dev/prod），否则 run_stack 直接退出
# 取值以 docker/.env 为准（当前为 dev）；临时切换用进程环境覆盖（进程环境优先：
# 进程环境 > docker/.env > 仓库根 .env；--test-db 注入的 POSTGRES_DB 不会被文件覆盖）
python docker/build_stack.py --check          # 引擎体检，20s 内必回
python docker/build_stack.py                  # 或只构建变动服务，见 §3.2
python docker/run_stack.py up --build --test-db         # 隔离测试库（实机回归/验收）
python docker/run_stack.py up --build --allow-shared-db # 连共享业务库（真实栈预览；默认被守卫拒绝）
python docker/run_stack.py health             # 13+ 端点：HTTP/gRPC/infra
```

- **INT-453 启动守卫（owner B 口径）**：`docker/run_stack.py up`、`stack.py up/restart`
  与 `host_onestart.py start/restart` 启动前校验目标库（`POSTGRES_DB` / 宿主
  `DATABASE_URL`）。目标为共享业务库 `intelligent_audio_test` 且未显式放行时打印
  `[abort] INT-453 启动守卫…` 并返回非 0（零进程零写入）。放行：`--test-db`（等价
  `IAT_TEST_DB=1` 或 `POSTGRES_DB=intelligent_audio_test_test`）；真实库栈/走查用
  `--allow-shared-db`（等价 `IAT_ALLOW_SHARED_DB=1`）。**宿主链/执行机链**（`stack.py`
  宿主服务、`host_onestart.py`，含方案甲原样 `autostart.ps1` 的
  `stack.py up --no-docker`）在进程环境未设 `IAT_ALLOW_SHARED_DB` 时还会读取
  `logs/host_services/remote.env` 的 `IAT_ALLOW_SHARED_DB=1` 放行（进程环境显式
  0/false 优先于 remote.env，可临时禁用）。`host_onestart.py` 传 `--test-db` 会把
  `plan.runtime_values['DATABASE_URL']` 换库名为隔离测试库（`remote.env` 未给
  `DATABASE_URL` 时先经 `control.host_env()` 生成实际数据面连接串再只换库名）。

- 网关 `http://localhost:5700/health`；前端 `http://localhost:8080`（容器内 nginx 80，
  反代 `/api`、`/socket.io`）。
- 本地端口隔离（`docker/.env`）：PG 宿主 `5433`、网关 `5700`、前端 `8080`、
  gRPC 宿主 `53051/53061/53067/53068/53069/53091`、api_test `51071`、
  audio 数据面发布端口默认 `50054`，当前机器 `docker/.env` 覆盖为 `53052`
  （避开宿主 agent 的 50052，防自环）。
- 端口表唯一事实源：`shared/config/service_ports.py`；宿主端口可用 `*_PORT` 覆盖。
- **5433 冲突**：本地 compose 的 PG 宿主端口与方案甲 SSH 隧道的服务器 PG 映射同为 5433，
  两种形态不能同时起——切到“本地硬件 + 服务器数据面”前先停本地 postgres 容器或隧道。
- 方案乙（当前方案）下 5433 就是主库，不要为方案甲的正向隧道再占用它。
- 不要 `down -v`，除非确定要清库（需 `--yes`）。

### B. Docker 业务栈 + 宿主三件套（日常联调，硬件必须宿主）

```powershell
python stack.py up --test-db  # compose up + 宿主三件套（整栈切隔离测试库；真实库栈用 --allow-shared-db）
python stack.py status        # 容器 + 宿主服务端口
python stack.py health        # HTTP /health + gRPC/基础设施 TCP
python stack.py logs audio    # e2e/audio_agent/device（audio_agent.log / audio_agent_shim.log）
python stack.py restart host  # 只重启宿主三件套
python stack.py down          # 停宿主 + compose（保留数据卷）

# 只看宿主三件套的一键入口（直连优先、不通才起对应方案隧道，见 §4.6）：
# 共享库默认被 INT-453 拒绝：测试用 --test-db，真实库栈显式 --allow-shared-db
python host_onestart.py start --test-db
python host_onestart.py start --allow-shared-db
```

- 宿主服务解释器：`D:\00_env\conda_envs\intelligent_audio_test\python.exe`
  （可用 `HOST_SERVICE_PYTHON` 覆盖）；audio 真机模式先跑 pyaudio 自检，失败不重试。
- 宿主 `audio_agent`（AUDIO_ROLE=agent）需要真实声卡；`device_service` 需要 adb/hdc 与 USB 权限。
  数据面 `audio_service` 容器不碰声卡，其宿主发布端口（默认 50054、当前 53052）仅供本地客户端访问。

### C. 无 Docker 原生栈（应急）

```powershell
python native_stack.py start    # 网关 :5700，其余 5001-5010；独立 PG :5433
python native_stack.py status
python native_stack.py verify
python native_stack.py stop
```

### D. 方案乙：当前本机生产形态（本地 Docker 主栈 + 云端薄壳）

日常驻留形态：本地 compose 起全部业务容器 + 宿主三件套，云端只保留 frontend 与 eval_server。
启动顺序固定为「本地数据面 → 隧道 → 业务栈 → 宿主三件套」：

```powershell
# 1) 数据面：只起本地 PG/Redis（dev 叠加层提供宿主端口；自动读 docker/.env）
docker compose -p intelligent-audio-test -f docker/docker-compose.yml \
  -f docker/docker-compose.dev.yml up -d postgres redis
# 2) 隧道：先起反向 5700/6379 与正向 18888/18889，再起业务
pwsh -File ssh_tunnels_local.ps1 start
# 3) 业务容器：必须叠加 prod 覆盖层（提供 x-backend-env / MEDIA_STREAM_PUBLIC_BASE）
#    与 audio-cache 叠加层（挂载宿主音频持久缓存）；漏掉 overlay 会在 recreate 后丢缓存挂载
docker compose -p intelligent-audio-test -f docker/docker-compose.yml \
  -f docker/docker-compose.prod.yml -f docker/docker-compose.audio-cache.yml up -d
# 4) 宿主三件套（--no-docker；--audio-mode real 使用真实声卡）
python stack.py up --no-docker --audio-mode real
#    或一键入口（直连优先/按需起方案乙隧道，见 §4.6）：
#    python host_onestart.py
# 5) 自检
python stack.py health
```

- 登录自启用 local 三件套：计划任务/Startup 的 `IAT-SSHTunnel.vbs`、`IAT-SSHTunnel-Watchdog.vbs`、
  `IAT-HostServices.vbs`，以及 `scripts/host_services/autostart_local.ps1`；**不要**用方案甲的
  `ssh_tunnel.ps1` / `autostart.ps1`。
- 云端侧前置：`iat-cos-proxy` 必须 active；云端 frontend 的反代目标 `172.18.0.1:5700` 与
  云端 eval_server 的 Redis `172.18.0.1:6379` 都依赖本机反向隧道，隧道断了云端页面全 502。
- 方案乙使用**本机版** `logs/host_services/remote.env`：数据面指本机 `5433/6379`、宿主 gRPC
  指 `53061/53067/53068/53069/53091`、audio `53052`、`STORAGE_SERVER_FETCH_URL=http://127.0.0.1:5700`。
  该文件存在时 `stack.py up` 只起宿主三件套、**不代起 compose**，业务容器用上面的
  `docker compose ... up -d` 单独起；不要删除它。
- **本地音频持久缓存**（方案乙）：`docker/docker-compose.audio-cache.yml` 把
  `${AUDIO_CACHE_HOST_DIR:-D:/00_static/static}` 挂到 `/app/storage/static`，开启
  `STORAGE_LOCAL_CACHE_ENABLED/WRITE` 与 `RESULT_DUAL_WRITE_*`（音频上传双写、读取优先命中本地）。
  所有 recreate 业务容器的命令都必须带该 overlay；`build_stack.py` 只构建镜像，不会补挂载。
  宿主目录与历史记录 `D:\00_static\static\audios\...` 绝对路径同构，e2e/宿主测试零迁移即可命中。
- **音频播放走云端流代理**（方案乙）：`docker/.env` 的 `MEDIA_STREAM_PUBLIC_BASE=https://media2.xiaoe.site`
  经 prod 覆盖层注入 api_gateway/audio_service/task_service，播放 URL 变为
  `https://media2.xiaoe.site/media?path=…&token=…`，浏览器→云端 Caddy→`iat-cos-stream-proxy:18990`
  →COS 内网（支持 Range/206），**不再经本机隧道往返**。该变量留空即回退相对
  `/api/v1/audios/download`（网关代理），方案甲保持留空。

## 3. 生产发布（构建 → 备份 → 发布 → 验证 → 回滚）

> 3.1–3.6 是**方案甲（全云）**的流程，命令都在服务器执行。方案乙（当前本机 + 云端薄壳）
> 见 §3.7；两套流程的端口、compose 文件、镜像来源都不同，禁止混用。

### 3.1 发布前检查（方案甲，缺一不发布）

在服务器执行（有界）：

```bash
cd ~/iat-deploy
git rev-parse HEAD
df -h /                       # 磁盘余量
free -m
docker compose -p intelligent-audio-test ps
docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | grep intelligent-audio-test
curl -fsS --max-time 5 http://127.0.0.1:15000/health
ss -ltnp | grep -E '127\.0\.0\.1:50052\b'                 # audio 数据面容器（localhost 发布）
ss -ltnp | grep -E '10\.0\.0\.9:(50051|50052|50053)\b'    # 反向隧道入口（执行机硬件面）
```

再确认执行机侧 `50051/50052/50053` 本地可连、隧道进程存活（§4）。
生产库/项目名：`intelligent-audio-test`、DB `intelligent_audio_test`、
用户 `intelligent_audio_test`。

### 3.2 构建（干净、只构建变动服务）

```bash
cd ~/iat-deploy
git fetch --all --tags
git checkout <COMMIT_SHA>                 # 或 git reset --hard <COMMIT_SHA>，先确认无本地改动
python docker/build_stack.py <SERVICE>... # 例：api_gateway task_service
```

- **项目名决定镜像 tag**：脚本默认钉 `intelligent-audio-test`，产出
  `intelligent-audio-test-<service>:latest`；不要用别的 `-p`，否则发版拿不到新镜像。
- 退出码：`0` 成功；`2` 参数/前置错误；`3` 引擎不健康（构建期被打掉）；
  `4` 构建失败且旧镜像原样保留。`3` 按 `docker/README.md` §5 恢复，不要反复重试。
- audio 已拆两角色：**数据面 `audio_service` 是容器**（不进宿主，需随代码构建/发布）；
  执行机 `audio_agent`（硬件面）与 device/e2e 不构建镜像。

### 3.3 备份（发布前必做）

```bash
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BK=~/iat-deploy/backups/predeploy-<COMMIT_SHA>-$STAMP
mkdir -p ~/iat-deploy/backups
cd ~/iat-deploy/compose
docker compose -p intelligent-audio-test --env-file .env \
  -f docker-compose.yml -f docker-compose.prod.yml \
  exec -T postgres pg_dump -U intelligent_audio_test -Fc intelligent_audio_test > "$BK.dump"
test "$(stat -c %s "$BK.dump")" -gt 102400
sha256sum "$BK.dump" > "$BK.dump.sha256"
cp -p .env "$BK.env" && cp -p docker-compose.prod.yml "$BK.prod.yml"
```

同时给当前镜像留回滚 tag：

```bash
for s in api_gateway task_service evaluation_service report_service \
         algorithm_service auth_service api_test_service audio_service agent_service frontend; do
  docker tag intelligent-audio-test-$s:latest intelligent-audio-test-$s:rollback-$STAMP 2>/dev/null || true
done
```

### 3.4 发布（只重建目标服务）

```bash
cd ~/iat-deploy/compose
docker compose -p intelligent-audio-test --env-file .env \
  -f docker-compose.yml -f docker-compose.prod.yml \
  up -d --no-deps --no-build <SERVICE>...
```

- 不要带 `--profile container-e2e`：生产执行机常驻 e2e，服务器不跑 e2e 容器。
- `agent_service` 属 `agent` profile：单独发布必须显式带 `--profile agent`
  （`... --profile agent up -d --no-deps --no-build agent_service`），否则 compose 报
  `no such service`，容器会停在旧镜像成为项目里的孤儿（网关仍指向它，但版本不再更新）。
- `db_bootstrap` 在生产覆盖层已被置为空动作（`entrypoint: /bin/true`）。生产库靠 dump 恢复；
  若本次包含结构变更，先确认迁移脚本已在备份后手工执行且幂等，再发布依赖服务。
- 改 `EXECUTOR_HOST` / `ASR_TAILSCALE_IP` / OSS 配置后，需重建**所有**注入
  `x-backend-env` 的服务（api_gateway、task、evaluation、report、algorithm、auth、api_test、audio_service）。

### 3.5 验证

```bash
docker compose -p intelligent-audio-test ps
curl -fsS --max-time 5 http://127.0.0.1:15000/health     # {"status":"ok",...}
curl -fsS --max-time 5 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
docker compose -p intelligent-audio-test logs --tail=100 <SERVICE>
docker stats --no-stream
```

- 网关重建后必须顺手重启演示前端，避免 nginx 缓存旧网关 IP 造成 15173/16173 全 `/api` 502：
  `docker restart iat-react-frontend iat-uxvue-frontend`。
- 从外网验证 `http://106.54.49.79:15000/health`（或域名），并走一次登录→用例→dry 执行→报告
  四步冒烟；gRPC 链路抽查 `53061/53067/53068/53069/53091` 可连。
- 执行机侧复验 `50051/50052/50053`，确认服务器容器能实际调度到执行机（跑一个 dry 任务）。

### 3.6 失败回滚

```bash
cd ~/iat-deploy/compose
# 1) 恢复旧镜像 tag
docker tag intelligent-audio-test-<SERVICE>:rollback-$STAMP intelligent-audio-test-<SERVICE>:latest
# 2) 只重建该服务
docker compose -p intelligent-audio-test --env-file .env \
  -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps --no-build <SERVICE>
# 3) 复验 /health 与日志
```

数据库回滚会丢新写入：先停业务服务 → `pg_restore --clean --if-exists -U ... -d intelligent_audio_test <dump>`
→ 拉起服务；只在结构破坏且无法向前修复时执行，并先留当前库的二次 dump。

从 Windows 下发远程脚本（避免引号被吞）：

```powershell
$script = @'
set -euo pipefail
cd ~/iat-deploy/compose
docker compose -p intelligent-audio-test ps
curl -fsS --max-time 5 http://127.0.0.1:15000/health
'@
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($script -replace "`r`n", "`n")))
ssh -o BatchMode=yes ubuntu@106.54.49.79 "echo '$b64' | base64 -d | timeout --kill-after=10s 120s bash -s"
```

### 3.7 方案乙：当前方案的发布（本地主栈 + 云端薄壳）

**发布范围**：业务服务全部在本机；云端只发 `frontend` 与 `eval_server`，云端其它容器不再更新。

发布前检查（本地 + 云端各一遍）：

```powershell
# 本地
python stack.py status
curl.exe -fsS --max-time 5 http://127.0.0.1:5700/health
docker ps --format "{{.Names}}`t{{.Status}}" | Select-String "intelligent-audio-test"
# 隧道两条正向必须 OPEN（18888/18889），否则先 pwsh -File ssh_tunnels_local.ps1 start
```

```bash
# 云端（有界）
cd ~/iat-deploy/compose
docker compose -p intelligent-audio-test ps
curl -fsS --max-time 5 http://172.18.0.1:5700/health   # 反向隧道通才有 ok
curl -fsS --max-time 5 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
systemctl is-active iat-cos-proxy                      # 必须 active
df -h /
```

备份（本地库 + 本机镜像 rollback tag）：

```powershell
$STAMP = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
New-Item -ItemType Directory -Force backups | Out-Null
docker exec intelligent-audio-test-postgres-1 pg_dump -U intelligent_audio_test -Fc intelligent_audio_test > "backups\predeploy-$STAMP.dump"
foreach ($s in 'api_gateway','task_service','evaluation_service','report_service','algorithm_service','auth_service','api_test_service','audio_service','agent_service','frontend') {
  docker tag "intelligent-audio-test-${s}:latest" "intelligent-audio-test-${s}:rollback-$STAMP" 2>$null
}
```

本地构建 + 增量重建（仓库根；必须叠加 prod 与 audio-cache 两个 overlay）：

```powershell
python docker/build_stack.py <SERVICE>...
docker compose -p intelligent-audio-test -f docker/docker-compose.yml \
  -f docker/docker-compose.prod.yml -f docker/docker-compose.audio-cache.yml \
  up -d --no-deps --no-build <SERVICE>
python stack.py health
```

云端薄壳发布（只 frontend/eval_server；`localmigrate.yml` 必须带，否则 eval_server 会丢
`REDIS_URL` / `PLATFORM_INTERNAL_URL` 覆盖）：

```bash
cd ~/iat-deploy
git fetch --all --tags && git checkout <COMMIT_SHA>
cd compose
docker compose -p intelligent-audio-test --env-file .env \
  -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.localmigrate.yml \
  build frontend eval_server
docker compose -p intelligent-audio-test --env-file .env \
  -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.localmigrate.yml \
  up -d --no-deps --no-build frontend eval_server
```

云端音频流代理（改动 `migration/cos_stream_proxy.py` / Caddy 路由时执行，幂等）：

```powershell
pwsh -File migration/deploy_cos_stream_proxy.ps1   # scp + sudo bash 安装，重启 iat-cos-stream-proxy 与 gptlive-media-caddy
```

验证（方案乙）：

```powershell
python stack.py health                                   # 10/10 PASS 为基线
curl.exe -fsS --max-time 5 http://127.0.0.1:5700/health
# COS 下载链路：容器内真实 GET 一个对象，失败时先查 18889 与云端 iat-cos-proxy
docker exec intelligent-audio-test-api_gateway-1 python -c "from shared.clients.oss_client import OSSClient; c=OSSClient(); print(len(c.download_bytes('<KEY>')))"
# 播放 URL 生成（容器内直接调，避免登录链路）：应输出 https://media2.xiaoe.site/media?path=…&token=…
docker exec intelligent-audio-test-api_gateway-1 python -c "from shared.infrastructure.storage import storage; print(storage.build_download_url('oss://audios/<KEY>'))"
# 云端流代理直测：Range 应 206、全量 200、无 token 401
curl.exe -sS -o NUL -w '%{http_code} %{size_download}\n' -H 'Range: bytes=0-1023' '<上面输出的 URL>'
```

- 四步业务冒烟（写操作，需已确认可登录账号 + 宿主 mock 裁判 `0.0.0.0:5097`）：
  `$env:API_GATEWAY_PORT='5700'; $env:POSTGRES_PORT='5433'; python scripts/compose_stack_smoke.py --json`。
  脚本会临时把 `turn_eval` 维度 `api_url` 指向 `host.docker.internal:5097` 并在 finally 恢复。
- 回滚：`docker tag intelligent-audio-test-<SERVICE>:rollback-$STAMP intelligent-audio-test-<SERVICE>:latest`
  → 同一条 `up -d --no-deps --no-build` 重建；云端同理只回退 frontend/eval_server。
- **禁止**在云端执行方案甲的 `docker compose down`；云端薄壳以外的旧容器保持原样，不做清理。

## 4. 执行机与隧道运维（两套方案）

### 4.1 隧道启停（方案甲，执行机）

```powershell
pwsh -File ssh_tunnels.ps1 status     # 看 5433/6379/53052/53000 与 ssh 进程
pwsh -File ssh_tunnels.ps1 start      # 建立 -L 5433/6379/53052/53000 与 -R 10.0.0.9:50051-50053
pwsh -File ssh_tunnels.ps1 stop       # 按命令行匹配 106.54.49.79 精确停
```

- 登录自启版本：`scripts/host_services/ssh_tunnel.ps1`（含 `-R 172.18.0.1:50052/50053`）。
- 守护：`ssh_tunnels_watchdog.ps1`（20s 探 5433，断了自动 start）。
- 失败判据：`logs/ssh_tunnels.err.log`、`logs/host_services/ssh_tunnel.log`。
- `ExitOnForwardFailure=yes` 下端口冲突会直接退出：先确认没有第二份隧道进程。
- **一键入口已分组化**：`host_onestart.py` 回退方案甲隧道时不再调用 `ssh_tunnels.ps1`
  start/stop，而是只读解析其 `-L/-R`，按 §4.6 的 4 组分别起独立 ssh 进程（独立日志
  `logs/ssh_tunnels_<role>.err.log`）。`ssh_tunnels.ps1` 本体作为禁止改动资产保持原样，
  仅用于旧机器/手工单进程运维；两者不要同时运行（旧脚本 stop 会按 `106.54.49.79`
  匹配全部 ssh 进程）。

### 4.2 服务器侧检查反向隧道

```bash
ss -ltnp | grep -E ':(50051|50052|50053)\b'   # 应见 10.0.0.9（或 172.18.0.1）
grep -i '^GatewayPorts' /etc/ssh/sshd_config  # 必须 clientspecified
docker exec <api_gateway容器> python -c \
  "import socket;s=socket.create_connection(('10.0.0.9',50052),2);print('ok')"
# 数据面走容器 DNS，不依赖隧道：
docker exec <api_gateway容器> python -c \
  "import socket;s=socket.create_connection(('audio_service',50052),2);print('ok')"
```

`GatewayPorts` 改过后要 `systemctl reload ssh`；监听地址不对时容器永远连不上执行机。

### 4.3 执行机三件套自检

```powershell
Test-NetConnection 127.0.0.1 -Port 50051
Test-NetConnection 127.0.0.1 -Port 50052    # audio_agent（执行机硬件面）
Test-NetConnection 127.0.0.1 -Port 50053
python stack.py status
Get-Content logs\host_services\audio_agent.log -Tail 30
adb devices        # device_service 依赖
```

audio 真机模式启动前必须过 pyaudio 自检（`scripts/host_audio_service/check_pyaudio_health.py`）；
宏/鸿蒙链路还需 hdc 可用。执行机 `audio_agent` 无 DB/COS：日志出现数据库/OSS 报错说明
`remote.env` 未被裁剪或 `AUDIO_ROLE` 没设成 agent。

### 4.4 方案甲：本地调试服务器的数据面

`logs/host_services/remote.env` 已把 `DATABASE_URL` 指向 `127.0.0.1:5433`、
`REDIS_URL` 指向 `127.0.0.1:6379`、`AUDIO_SERVICE_GRPC_PORT=53052`（数据面经 -L 隧道）、
`AUDIO_AGENT_GRPC_PORT=50052`（本机硬件面）、`STORAGE_SERVER_FETCH_URL=http://127.0.0.1:53000`
（网关下载代理）。`control.py` 启动 audio 时会裁掉 DATABASE_URL/OSS_*，agent 用不到。
只在需要“本地硬件 + 服务器数据面”时保留该文件；切回纯本地栈时改名移除，
否则 `control.py` 会把 e2e/device 连到生产库（§1 红线 1）。

### 4.5 方案乙隧道（本机 ↔ 云端薄壳）

```powershell
pwsh -File ssh_tunnels_local.ps1 status   # 正向 18888/18889；云端 172.18.0.1:5700/6379 反向
pwsh -File ssh_tunnels_local.ps1 start
pwsh -File ssh_tunnels_local.ps1 stop
```

- 正向 `18888`：本机业务容器 `EVAL_SERVER_URL=http://host.docker.internal:18888` → 云端 eval_server。
- 正向 `18889`：本机业务容器 `OSS_DOWNLOAD_PROXY_URL=http://host.docker.internal:18889` → 云端
  `iat-cos-proxy` → COS 内网。**只有下载走这条**；上传/HEAD/管理操作仍直连 COS。
- 音频**播放**不经隧道：`MEDIA_STREAM_PUBLIC_BASE=https://media2.xiaoe.site` 时浏览器直连云端
  Caddy `/media` → `iat-cos-stream-proxy:18990` → COS 内网，本机带宽与 18889 隧道压力不参与播放。
  仅当该变量留空时才回退到网关 `/api/v1/audios/download`。
- 反向 `5700`：云端 frontend nginx `set $api_gateway http://172.18.0.1:5700` → 本机网关。
- 反向 `6379`：云端 eval_server `REDIS_URL=redis://172.18.0.1:6379/0` → 本机 Redis。
- 守护 `ssh_tunnels_local_watchdog.ps1`（20s 探 `18888`）；登录自启见 §2D。
- 排障入口：`Get-NetTCPConnection -State Listen -LocalPort 18888,18889`；云端
  `curl -fsS http://172.18.0.1:5700/health` 与 `journalctl -u iat-cos-proxy -n 50`。
- **一键入口已分组化**：`host_onestart.py` 回退方案乙隧道时只读解析
  `ssh_tunnels_local.ps1`，拆成 reverse/eval/download 3 组独立 ssh 进程（见 §4.6，
  日志 `logs/ssh_tunnels_local_<role>.err.log`），不调用脚本 start/stop；脚本保持原样，
  旧版脚本/守护仅用于手工运维，不要与 host_onestart 分组隧道同时跑。
- **不要**在方案乙机器上跑方案甲的 `ssh_tunnels.ps1`：它的 `-L 5433/6379` 会与本机 PG/Redis 冲突，
  `-R 10.0.0.9:50051-50053` 也不是当前机制的入口。

### 4.6 宿主三件套一键启动（直连优先 + 方案甲/乙隧道分组隔离）

仓库根 `host_onestart.py` 是本地执行器三件套（e2e / audio_agent / device）的一键入口。
启停仍委托 `scripts/host_services/control.py`（与 `stack.py` 同款函数/顺序），不碰 compose、
不重启线上、不修改任何隧道脚本。

```powershell
python host_onestart.py                      # 默认 = start：直连优先，直连不通才起本方案分组隧道（共享库默认被守卫拒绝）
python host_onestart.py start --test-db      # 三件套切隔离测试库 intelligent_audio_test_test
python host_onestart.py start --allow-shared-db   # 显式放行连共享业务库（真实库栈/走查例外）
python host_onestart.py start --audio-mode shim   # 无声卡环境影子音频（同 stack.py）
python host_onestart.py plan                 # 只解析并打印连接方案、分组与端点，不启动
python host_onestart.py status               # 宿主服务 PID/端口 + 各隧道分组状态 + 数据面端点
python host_onestart.py health               # 宿主三件套 + 数据面 + 各隧道分组独立判据（PASS/FAIL）
python host_onestart.py restart host         # 只重启三件套
python host_onestart.py restart tunnel       # 重启本方案全部隧道分组（可加 --tunnel-role）
python host_onestart.py restart all          # 三件套 + 本方案隧道分组
python host_onestart.py stop                 # 只停三件套
python host_onestart.py stop --tunnel        # 先停三件套，再停本方案隧道分组
# 单独启停/查看/看护某一个隧道分组（独立 ssh 进程）：
python host_onestart.py tunnel start --tunnel-role media
python host_onestart.py tunnel restart --tunnel-role download --scheme beta
python host_onestart.py tunnel stop --tunnel-role grpc --scheme alpha
python host_onestart.py tunnel status --tunnel-role reverse
python host_onestart.py tunnel health --tunnel-role eval
python host_onestart.py tunnel watchdog --tunnel-role download --interval 20   # 只探本组端口
python host_onestart.py tunnel watchdog --once --tunnel-role media            # 单轮自检/重启
```

通用参数：`--mode auto|direct|tunnel`（默认 `auto`）、`--scheme alpha|beta`、
`--remote-env <路径>`、`--probe-timeout <秒>`、`--tunnel-timeout <秒>`、
`--tunnel-role all|infra|grpc|media|reverse|eval|download`（缺省 `all`）。

**部署口径（owner 裁定）**：

1. **方案甲/乙都优先直连，直连可达就不起任何隧道**：`logs/host_services/remote.env` 配
   `IAT_CONNECT_MODE=direct` + `IAT_SERVER_HOST=<服务器地址>`，端口写服务器**实际发布端口**。
   脚本按 `control.py` 同一口径把数据面端点（`DATABASE_URL` / `REDIS_URL` /
   `STORAGE_SERVER_FETCH_URL` 与 `*_SERVICE_HOST` + `*_GRPC_PORT`）里的回环地址换成
   `IAT_SERVER_HOST` 后逐个 TCP 探测；**全部可达才算直连可用，直连可用就不启动任何
   SSH 隧道分组（甲 4 组/乙 3 组都不起）**。未写 `IAT_CONNECT_MODE` 但给了
   `IAT_SERVER_HOST` 时 `auto` 同样先探测直连；`--mode direct` 强制直连、探测失败直接报错
   **不回退隧道**。`AUDIO_SERVICE_HOST` 与 `control.py` 一样不参与直连改写，直连执行机
   须在 remote.env 显式写服务器地址/端口；指向本机回环 `50052`（audio_agent 端口）会被
   判定为自环并拒绝直连。若服务器 `audio_service` 只发布在 `127.0.0.1:50052`，直连探测
   会因该端点不可达而回退隧道，属预期。
2. **直连探测不通/失败才回退隧道**：`IAT_CONNECT_MODE=tunnel`（或 `auto` 下直连探测失败），
   数据面统一 `127.0.0.1`。方案甲按 `ssh_tunnels.ps1` 的 `-L` 反查把服务器发布口换算成本机
   隧道口（`5432→5433`、`50052→53052`、`15000→53000`，`53061/53067/53068/53069/53091`
   不变）。回退**不改写 remote.env**，只在本次启动进程内把换算后的端点注入 `control.py`；
   下次执行仍先探测直连。
3. **隧道分组（各自独立 ssh 进程、独立启停/标识/日志/就绪判据）**：
   两套隧道脚本只读解析为转发/反向模板，由 `host_onestart.py` 按分组分别起独立 ssh 进程
   （命令行带 `-o SendEnv=IAT_TUNNEL_<SCHEME>_<ROLE>` 进程标识；stop/status 只按本组
   标识匹配进程，不误杀其他分组/方案；配置与探测端口不符直接报错）：

   | 方案 | 分组 role | 转发/反向 | 独立就绪判据（watchdog 只探本组端口） | 日志（`logs/`） |
   |---|---|---|---|---|
   | 甲 alpha | `infra` | `-L 5433→PG(5432)`、`-L 6379→Redis(6379)` | 探 `5433` | `ssh_tunnels_infra.err.log` |
   | 甲 alpha | `grpc` | `-L 53061/53067/53068/53069/53091` | 探 `53061` | `ssh_tunnels_grpc.err.log` |
   | 甲 alpha | `media` | `-L 53000→网关 15000`（音频下载代理）+ `-L 53052→audio_service`（流音频字节） | 探 `53000`、`53052` | `ssh_tunnels_media.err.log` |
   | 甲 alpha | `reverse` | `-R 10.0.0.9:50051 e2e`、`:50052 audio_agent`、`:50053 device`、`:51071 api_test` | 独立 ssh 进程存活（启动前清理服务器残留反向绑定） | `ssh_tunnels_reverse.err.log` |
   | 乙 beta | `reverse` | `-R 172.18.0.1:5700`、`127.0.0.1:15000`、`172.18.0.1:6379` | 独立 ssh 进程存活 | `ssh_tunnels_local_reverse.err.log` |
   | 乙 beta | `eval` | `-L 18888→eval_server(8888)` | 探 `18888` | `ssh_tunnels_local_eval.err.log` |
   | 乙 beta | `download` | `-L 18889→iat-cos-proxy(18889)`（独占） | 探 `18889` | `ssh_tunnels_local_download.err.log` |

   - 方案甲/乙两套环境完全独立，各自不混用、不共进程、不互相占端口：甲只允许
     5433/6379/530xx/53000，乙只允许 18888/18889；脚本校验必需端口齐全且不含另一方案端口，
     并校验每个端口恰好落在本方案某个分组内。
   - **甲/乙脚本保持原样**：`ssh_tunnels.ps1`（禁止改动资产）与 `ssh_tunnels_local.ps1`
     一字不改，只读解析；`host_onestart.py` 不再调用两份脚本的 start/stop/status。
     旧版脚本/`ssh_tunnels*.ps1` watchdog 仅用于手工单进程运维，不要与 `host_onestart.py`
     分组隧道同时运行。
   - **独立失败判据**：
     * 启动时各组分别 `start → wait(本组判据)`，任一组启动失败/未就绪不短路其他组的启动与
       判定；**方案甲必需组为 `infra/grpc/media`；方案乙唯一必需组是 `eval`（`download`/
       `reverse` 失败不阻塞三件套但整体返回非 0）**。`start` 即使 `--tunnel-role` 只选了
       子集，启动三件套前也会复核本方案全部 `HOST_REQUIRED_ROLES` 就绪（未选中的必需组按
       本组端口/进程判据检查），必需组未就绪一律跳过三件套；分组单独启停/看护请用 `tunnel`
       子命令。甲 `reverse` 组、乙 `download`/`reverse` 组失败不阻塞宿主三件套启动，但整体
       返回非 0 并在 health 标 FAIL。
     * 直连模式下传入不适用当前方案的 `--tunnel-role` 只打印 `[warn]` 提示、不报错；
       适用本方案的 `--tunnel-role` 在直连时打印 `[skip]` 提示后照常启动/检查。
     * `health` 按组输出独立 section（`[<分组名>（独立进程）]`）；数据面端点组自动排除
       甲 `media`（53000/53052）与乙 `download`（18889）端口，媒体/下载分组失败不会把
       数据面或其他分组判成 FAIL，反之亦然。
     * `status` 分别显示各分组 UP/DOWN、pid、本组端口 OPEN/closed；`tunnel status/health`
       只报告所选 `--tunnel-role`。
     * `tunnel watchdog [--tunnel-role <role>]`：只探该组端口（反向组只看独立进程存活），
       仅重启坏掉的那一组；可为每个分组各起一个 watchdog 进程，或用 `--tunnel-role all`
       在一个循环内分别独立看护。`--once` 跑一轮。
4. **红线**：`ssh_tunnels.ps1` / `ssh_tunnels_watchdog.ps1` / `scripts/host_services/ssh_tunnel.ps1`
   / `autostart.ps1` 仍一字不改；不在方案乙机器上调用方案甲分组，反之亦然；
   `stop --tunnel` / `restart tunnel` 只操作本方案分组进程；隧道模式下 `--tunnel-role`
   不属于当前方案（如甲机传 `download`）直接报错退出（直连模式只提示不报错）。
   `ssh_tunnels.ps1` / `ssh_tunnels_local.ps1` 物理文件未修改，作为上述解析模板保留。

remote.env 直连样例（方案甲执行机；`<DB_PASSWORD>` 按实际，敏感文件不入库）：

```dotenv
IAT_DEPLOY_SCHEME=alpha
IAT_CONNECT_MODE=direct
IAT_SERVER_HOST=106.54.49.79
DATABASE_URL=postgresql://intelligent_audio_test:<DB_PASSWORD>@127.0.0.1:5432/intelligent_audio_test
REDIS_URL=redis://127.0.0.1:6379
STORAGE_SERVER_FETCH_URL=http://127.0.0.1:15000
TASK_SERVICE_HOST=127.0.0.1
TASK_SERVICE_GRPC_PORT=53061
ALGORITHM_SERVICE_HOST=127.0.0.1
ALGORITHM_SERVICE_GRPC_PORT=53067
REPORT_SERVICE_HOST=127.0.0.1
REPORT_SERVICE_GRPC_PORT=53068
AUTH_SERVICE_HOST=127.0.0.1
AUTH_SERVICE_GRPC_PORT=53069
EVALUATION_SERVICE_HOST=127.0.0.1
EVALUATION_SERVICE_GRPC_PORT=53091
AUDIO_SERVICE_HOST=106.54.49.79
AUDIO_SERVICE_GRPC_PORT=50052
AUDIO_AGENT_GRPC_PORT=50052
```

remote.env 直连样例（方案乙本机主栈；跨机执行机把 `IAT_SERVER_HOST` 与端口换成主栈实际地址/发布口）：

```dotenv
IAT_DEPLOY_SCHEME=beta
IAT_CONNECT_MODE=direct
IAT_SERVER_HOST=127.0.0.1
DATABASE_URL=postgresql://intelligent_audio_test:<DB_PASSWORD>@127.0.0.1:5433/intelligent_audio_test
REDIS_URL=redis://127.0.0.1:6379
STORAGE_SERVER_FETCH_URL=http://127.0.0.1:5700
TASK_SERVICE_HOST=127.0.0.1
TASK_SERVICE_GRPC_PORT=53061
ALGORITHM_SERVICE_HOST=127.0.0.1
ALGORITHM_SERVICE_GRPC_PORT=53067
REPORT_SERVICE_HOST=127.0.0.1
REPORT_SERVICE_GRPC_PORT=53068
AUTH_SERVICE_HOST=127.0.0.1
AUTH_SERVICE_GRPC_PORT=53069
EVALUATION_SERVICE_HOST=127.0.0.1
EVALUATION_SERVICE_GRPC_PORT=53091
AUDIO_SERVICE_HOST=127.0.0.1
AUDIO_SERVICE_GRPC_PORT=53052
AUDIO_AGENT_GRPC_PORT=50052
```

## 5. 前端发布

- 生产前端镜像 `intelligent-audio-test-frontend`，容器内 nginx:80，宿主 8080；
  反代 `/api`、`/socket.io`、`/ws`，与 `frontend-react/rsbuild.config.ts` 的 dev proxy 同契约。
- 认证模式不进构建产物，运行时 `GET /auth/mode` 读取；`AUTH_MODE` 改后重建网关即可。
- 重新发布前端镜像后，若用户浏览器仍开着旧页面，懒加载的 hash chunk 会 404：
  构建新镜像时把上一版 `assets/` 合并进新 dist（新文件覆盖同名），或至少保留旧镜像 tag
  供快速回滚，并提示用户强刷。
- 演示前端 15173/16173 的产物发布用 `docker/deploy_demo_frontends.ps1`；
  它带产物来源校验，发布后按 §3.5 重启演示前端。

## 6. 故障速查

| 症状 | 先查 | 处置 |
|---|---|---|
| 15173/16173 全 `/api` 502 | 网关是否刚被 recreate；`docker logs iat-react-frontend` | `docker restart iat-react-frontend iat-uxvue-frontend`；镜像含 INT-2067 动态 resolver 时 ≤30s 会自愈，旧镜像必须手工重启 |
| 服务器调执行机 gRPC `Unavailable` | §4.2 的 `ss` 输出、执行机端口、`GatewayPorts` | 重启隧道；执行机拉起对应服务；核对 `EXECUTOR_HOST` |
| 本地 5433/6379 连不上 | 隧道进程、`ssh_tunnels.err.log` | `ssh_tunnels.ps1 start`，看是否端口冲突 |
| 容器 `unhealthy` | `docker compose logs --tail=100 <svc>`；`/health` | 缺 env（AUTH_MODE/OSS/主密钥）最常见；补齐后只重建该服务 |
| 构建退出码 3 | Docker 引擎/VM uptime | 按 `docker/README.md` §5 有界探测与恢复，低峰重试单服务 |
| OSS 403 / 文件写到本地 | `.env` 里 `OSS_*` 与 `STORAGE_FALLBACK_ENABLED` | 生产固定 `false`（写失败直接报错）；凭证来自 `~/cos_use/cos.env`，改后重建所有注入了 `x-backend-env` 的服务 |
| 前端能开但接口 401/403 | `AUTH_MODE`、`/auth/mode`、令牌过期 | 重建网关使配置生效；生产不要用 `admin/admin123` |
| 磁盘满 | `docker system df`、`df -h` | 只清 dangling 构建缓存与旧 release 包，保留最近两版镜像/备份，不动数据卷 |
| 方案乙：云端页面能开但 `/api` 全 502 | 本机反向隧道 `5700`、`curl 172.18.0.1:5700/health` | `ssh_tunnels_local.ps1 start`；确认本机网关与前端容器正常 |
| 方案乙：云端 eval_server 报 Redis 连接失败 | 反向隧道 `6379`、本机 Redis | 起 local 隧道；核对 `REDIS_URL=redis://172.18.0.1:6379/0` |
| 方案乙：本地评估卡在 evaluating / 超时 | 正向 `18888`、云端 eval_server `127.0.0.1:8888` | 起 local 隧道；查云端 eval_server 日志与 ASR 连通 |
| 方案乙：COS 下载 403/超时/走公网 | `18889` 监听、云端 `systemctl is-active iat-cos-proxy`、代理日志 | 起隧道或重启 unit；容器内 `OSS_DOWNLOAD_PROXY_URL` 必须是 `http://host.docker.internal:18889` |
| 方案乙：浏览器播放 404/401/无法拖动进度 | `https://media2.xiaoe.site/media?...`、云端 `systemctl is-active iat-cos-stream-proxy`、Caddy `@iat_audio_stream` | 重启 `iat-cos-stream-proxy` 与 `gptlive-media-caddy`；核对 `MEDIA_STREAM_PUBLIC_BASE` 与两侧 `OSS_SECRET_KEY`（token 派生密钥）一致 |
| 方案乙：播放地址仍是相对 `/api/v1/audios/download` | 容器 env `MEDIA_STREAM_PUBLIC_BASE` | 重建 api_gateway/audio_service/task_service，且必须叠加 `docker-compose.prod.yml` |
| 方案乙：本地音频缓存不生效/容器重建后丢失 | `docker inspect <容器>` 的 `/app/storage/static` 挂载、`AUDIO_CACHE_HOST_DIR` | 重建时补 `-f docker/docker-compose.audio-cache.yml`；核对 `STORAGE_LOCAL_CACHE_*` 与 `RESULT_DUAL_WRITE_*` |
| 方案乙：容器下载报 `NoSuchKey`/403 | 对象 key、子账号桶权限、`STORAGE_FALLBACK_ENABLED` | key 错就是 `NoSuchKey`；桶级 HeadBucket 403 属已知权限，固定 `STORAGE_FALLBACK_ENABLED=false` |

## 7. 已知边界

- e2e/device/**audio_agent** 永不容器化（声卡、USB、ADB 绑定宿主）；生产不启用 `container-e2e`。
- audio 拆分后 `audio_service` **数据面**在 compose 内（服务器 localhost:50052），
  执行机 `audio_agent` 是硬件面；两者共用 proto，客户端按 RPC 分 channel。
- `transfer_agent` 跨区部署，不在生产 compose 内，属已知缺口。
- `db_bootstrap` 在生产覆盖层被禁用；生产库由 dump 恢复，结构变更必须人工迁移 + 先备份。
- `agent_service` 生产已启用（`AGENT_ENABLED=true`），用 `agent` profile 且不发布宿主端口；挂载 `skills/`（ro）、`memory`（rw）、
  `agent_service/config`（ro）三处缺一即启动失败。改 `skills/` 后重启容器生效；
  `AGENT_CREDENTIAL_MASTER_KEY` 在 `LOG_ENVIRONMENT=prod` 必填。
- 方案甲当前生产 `.env` 由 `make_prod_env.py` 生成，`AUTH_MODE=dev`、默认管理员 `admin/admin123`：
  对外暴露前必须改 `prod` 并显式建号，否则属高危配置。
- `api_test_service` 不发布宿主端口（多副本走容器 DNS），不要用宿主端口探活。
- 项目名固定 `intelligent-audio-test`：换项目名会生成孤儿镜像，发版看不到新镜像。
- 方案乙云端只保留 `frontend` 与 `eval_server`；旧 compose 容器/`rustfs` 与旧文件遗留但业务不再使用，
  不做清理，以免影响方案甲的另一台机器。
- 方案乙对象存储统一用云端 COS：本地容器下载必须经 `18889` 代理（复用 COS 内网），上传/HEAD 直连；
  `OSS_DOWNLOAD_PROXY_URL` 为空时客户端复用主客户端（方案甲零变化）。
- 方案乙音频播放走云端只读流代理：URL 由 `MEDIA_STREAM_PUBLIC_BASE` 决定，token 与网关同算法
  （`shared/infrastructure/media_token.py`，密钥缺省由 `OSS_SECRET_KEY` 派生）——云端 env 与本地
  `docker/.env` 的 OSS 凭据必须一致，否则 401。代理只允许 GET/HEAD 与 `ALLOWED_PREFIXES`（默认 audios）。
- 方案乙本地音频持久缓存：宿主 `D:/00_static/static`（即 `LOCAL_STORAGE_ROOT`），容器内
  `/app/storage/static`；读取优先命中、上传音频双写，未命中回源 COS 并落盘。**不使用**本地 rustfs
  （rustfs 仅遗留定位结果/归档，不承载音频热读）。
- 方案乙不生成 `logs/host_services/remote.env`；该文件是方案甲执行机形态的开关，存在时 `stack.py`
  会跳过 compose。两套方案不能在同一台机器同时起（PG/Redis 端口 5433/6379 冲突）。

## 8. 收尾验收清单

> 前 8 项为方案甲；方案乙见末尾 5 项。

- [ ] `docker compose -p intelligent-audio-test ps` 全核心容器 running/healthy
- [ ] `curl -fsS http://127.0.0.1:15000/health` 返回 `status: ok`
- [ ] 外网 `http://106.54.49.79:15000/health` 200；前端 8080/15173 可打开
- [ ] 服务器侧 `10.0.0.9:50051-50053` 监听正常、`127.0.0.1:50052` 数据面容器健康，执行机三件套端口可连
- [ ] 一条 dry 任务从建用例到报告全链路通过
- [ ] 无遗留远程脚本（`ps -eo pid,ppid,cmd | grep -E 'bash|python3|psql'` 中无 PPID=1 的异常常驻）
- [ ] 备份文件、sha256、回滚镜像 tag 均已落盘并记录路径
- [ ] `df -h`、`docker stats --no-stream` 回到基线
- [ ] 方案乙：本地 `python stack.py health` 全 PASS，网关 `5700` / 前端 `8080` 可用
- [ ] 方案乙：`18888`/`18889` 正向与云端 `172.18.0.1:5700/6379` 反向均在监听
- [ ] 方案乙：云端 `iat-cos-proxy` active，容器内真实对象 GET 成功（走代理）
- [ ] 方案乙：云端 `iat-cos-stream-proxy` active，`media2.xiaoe.site/media` Range 请求返回 206
- [ ] 方案乙：播放 URL 为 `https://media2.xiaoe.site/media?…`，浏览器可流式播放/拖动
- [ ] 方案乙：业务容器挂载 `AUDIO_CACHE_HOST_DIR` → `/app/storage/static`，宿主 audios 命中
- [ ] 方案乙：云端 `http://127.0.0.1:8080/` 200 且 `http://172.18.0.1:5700/health` 为 ok
- [ ] 方案甲：原脚本与默认值未被改动（`git diff` 无 `ssh_tunnels.ps1` 等文件）
