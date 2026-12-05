# Docker Compose 部署（INT-272）

全栈（3 infra + 容器化后端 + 前端）纳入 Docker Compose 编排；e2e/audio_agent/device
由宿主机进程提供（`python stack.py up`）。服务生命周期归
Docker daemon，与一切 agent run 树彻底解耦——run 退出收割不带走任何服务，
run_all 启动清场也不会击穿栈（清场模式已废除）。

> **落地状态**：2026-10-16（INT-472）容器化部署落地——本机实测 compose 全栈 up、
> 健康探测全绿、四步冒烟通过（登录→建用例→dry 执行→报告，自建自清零残留）。
> 落地缺陷修复见「已知边界」§1/§2。

## 快速开始

```bash
# 1. 环境变量（仓库根 .env 或 export；AUTH_MODE 必填，前端运行时经 GET /auth/mode 读取）
#    完整清单见 docker/.env.compose.example
export AUTH_MODE=dev

# 2. 拉起全栈（构建 + 分离模式启动；容器归 daemon 托管）
python docker/run_stack.py up --build

# 3. 健康探测（13+ 端点：10 个 HTTP /health + 前端 + 11 gRPC TCP + 3 infra）
python docker/run_stack.py health

# 4. 停止（保留数据卷）
python docker/run_stack.py down

# 危险：连数据卷一起删（清库），需 --yes
python docker/run_stack.py down -v --yes
```

首次 `up` 会先启动 postgres/redis/rustfs + `db_bootstrap` 一次性引导 job
（建表 69 张 → 幂等迁移 → RBAC 种子），引导完成（service_completed_successfully）
后业务服务才启动。已初始化的库重复 up 时引导幂等跳过，秒级完成。
`AUTH_MODE=prod` 时引导 job 不种子 dev 引导用户（缺省弱口令管理员禁止进入
生产形态，生产管理员由运维显式建号）；off/dev 形态行为不变。

## 端口映射（与宿主形态完全一致，下游用例不改）

端口唯一注册表：`shared/config/service_ports.py`。宿主缺省映射：

| 服务 | 宿主端口 | 容器端口 |
|---|---|---|
| api_gateway | 5000 | 5000 |
| task_service | 5001 / 51061 | 同左 |
| e2e_test_service | 5002 / 50051（**宿主默认**） | 5002 / 50051（仅 `--profile container-e2e`） |
| api_test_service | **不发布**（UC-1001，容器网络内互访，多副本 DNS 轮询） | 5003 / 51071 |
| evaluation_service | 5004 / 51091 | 同左 |
| report_service | 5006 / 51068 | 同左 |
| algorithm_service | 5007 / 51067 | 同左 |
| api_adapter_service | 5008 / 51081 | 同左（INT-1176 已删除的独立适配服务） |
| auth_service | 5009 / 51069 | 同左 |
| transfer_agent | 5010 / 51101 | 同左 |
| audio_service (gRPC-only，数据面) | 50054（`AUDIO_SERVICE_PUBLISHED_PORT`，避开宿主 agent 50052） | 50052 |
| audio_agent (gRPC-only，硬件面) | 50052（宿主进程） | — |
| device_service (gRPC-only) | 50053 | 50053 |
| frontend (nginx) | **8080** | 80 |
| postgres | 5432 | 5432 |
| redis | 6379 | 6379 |
| rustfs | 9000 (S3) / 9001 (Console) | 同左 |

上表为快照口径，gRPC 端口以 `shared/config/service_ports.py` 为唯一注册表
（51061-51101 为 Hyper-V 排除段规避后的现役注册值）。宿主端口全部可用环境
变量覆盖（`*_PORT`，见 `.env.compose.example`）——切换窗口期与宿主旧栈并存
验证时，用端口覆盖拉第二套栈即可。

## 当前方案：本机主栈 + 云端薄壳

本机（当前开发机）用 `docker/.env`（不入库）覆盖端口与外部依赖，业务栈需叠加
`docker-compose.prod.yml`（统一注入对象存储/执行机等 `x-backend-env`）与
`docker-compose.audio-cache.yml`（挂载宿主音频持久缓存）：

| 项 | 本机值 |
|---|---|
| 网关 / 前端 | `5700` / `8080` |
| PG / Redis 宿主端口 | `5433` / `6379` |
| audio_service 发布端口 | `53052`（默认 50054，避开宿主 agent 50052） |
| api_test 宿主 gRPC | `51071` |
| `EVAL_SERVER_URL` | `http://host.docker.internal:18888`（隧道 → 云端 eval_server） |
| `OSS_DOWNLOAD_PROXY_URL` | `http://host.docker.internal:18889`（仅下载走代理） |
| `MEDIA_STREAM_PUBLIC_BASE` | `https://media2.xiaoe.site`（播放走云端 `/media` 流代理） |
| `EXECUTOR_HOST` / `API_TEST_ADVERTISE_HOST` / `API_TEST_SERVICE_HOST` | `host.docker.internal` |

启动顺序与发布细节见 [部署指南 §4.1](部署指南.md#41-当前方案本地生产形态本机长期驻留)。

- 隧道：`ssh_tunnels_local.ps1` 建立正向 `18888/18889` 与云端反向
  `172.18.0.1:5700/6379`；原方案的 `ssh_tunnels.ps1` 等脚本保持不动。
- 云端薄壳只跑 `frontend`（nginx 反代 `http://172.18.0.1:5700`）与 `eval_server`
  （`REDIS_URL=redis://172.18.0.1:6379/0`、`PLATFORM_INTERNAL_URL=http://172.18.0.1:5700`），
  后两者由 `docker-compose.localmigrate.yml` 覆盖，重建时必须带上该文件。
- COS 下载：云端 systemd `iat-cos-proxy`（`127.0.0.1:18889`）仅放行
  `*.myqcloud.com:443`；本机容器经 `host.docker.internal:18889` 复用 COS 内网。
  上传/HEAD/管理操作仍直连；`OSS_DOWNLOAD_PROXY_URL` 为空时客户端复用主客户端，
  原方案行为不变。
- 音频播放：`MEDIA_STREAM_PUBLIC_BASE` 非空时播放 URL 为
  `https://media2.xiaoe.site/media?path=…&token=…`，浏览器 → 云端 Caddy →
  systemd `iat-cos-stream-proxy`（`127.0.0.1:18990`）→ COS 内网，支持 Range/206，
  不经本机隧道；留空回退相对 `/api/v1/audios/download`。
- 本地音频持久缓存：`docker-compose.audio-cache.yml` 把
  `${AUDIO_CACHE_HOST_DIR:-D:/00_static/static}` 挂到 `/app/storage/static`，
  开启读取优先命中与上传双写；recreate 时必须带该 overlay，否则缓存挂载丢失。
- 增量重建（仓库根，`-f docker/docker-compose.yml` 会自动读取 `docker/.env`）：

  ```powershell
  python docker/build_stack.py <SERVICE>...
  docker compose -p intelligent-audio-test -f docker/docker-compose.yml `
    -f docker/docker-compose.prod.yml -f docker/docker-compose.audio-cache.yml `
    up -d --no-deps --no-build <SERVICE>
  ```

- 两套方案不能同机同时跑（`5433/6379` 冲突）；原方案依赖的脚本与默认值
  （executor `API_TEST_ADVERTISE_HOST=10.0.0.9`、`OSS_DOWNLOAD_PROXY_URL` 默认空）
  不得修改。

## 运行时纪律（成员裁定口径）

- agent 运行时只做 `docker compose up/down` 与健康探测（或等价的
  `python docker/run_stack.py ...`），**禁止宿主机直起进程**；
- **禁止启动期整树清场**：compose 启动遇宿主端口被占用一律报错退出，
  交执行者处置，绝不自动 kill；旧的宿主起栈器（含其 `cleanup_occupied_ports`）
  已随单一入口 `stack.py` 删除；
- 验收与开发 run 一律**只连不拉**。

## 镜像

- `docker/Dockerfile.<服务名>`：每个容器化后端服务一份独立 Dockerfile（原「单镜像多 CMD」
  的统一 `Dockerfile.service` 已删除，2026-10-30），含 ffmpeg + adb + portaudio 构建依赖；
  shared 以源码随镜像打包。audio_agent（声卡/WASAPI，执行机宿主）与
  device_service（USB/ADB）依赖宿主硬件，按宿主形态运行，无容器镜像；
  audio_service 数据面已容器化（`Dockerfile.audio_service`，不初始化 PyAudio）。
- `docker/Dockerfile.db_bootstrap`：一次性引导 job 镜像（同 requirements）。
- `docker/Dockerfile.frontend`：前端生产构建（frontend-react：pnpm + rsbuild → nginx 反代
  `/api`、`/socket.io`、`/ws`，契约与 `frontend-react/rsbuild.config.ts` 的 dev proxy 一致）。
  认证模式不进构建产物，由前端运行时 `GET /auth/mode` 读取。

镜像/网络加速：`PY_IMAGE` / `APT_MIRROR` / `NODE_IMAGE` / `POSTGRES_IMAGE` / `REDIS_IMAGE` /
`RUSTFS_IMAGE` / `PIP_INDEX_URL` 环境变量按需覆盖（`docker-compose.yml` 顶部的
`x-backend-build-args` 把 `PY_IMAGE` / `APT_MIRROR` / `PIP_INDEX_URL` 注入全部 10 个后端服务的
构建；缺省值 `APT_MIRROR` = 清华源、`PIP_INDEX_URL` = `pypi.org`。注意 `PY_IMAGE` 目前只有
`Dockerfile.db_bootstrap` 声明并消费，其余 9 个仍是 `FROM python:3.11-slim` 浮 tag，
见 `docker/README.md` §3.1）。

**构建链路（INT-1820）**：构建入口是 `python docker/build_stack.py`，带引擎体检、容器身份
对照与失败判定；deb 源 502、构建期引擎崩溃的可重复命令清单见
`docker/README.md`。

## 数据持久化（volumes）

- `postgres_data`：业务库；`rustfs_data`：对象存储；`service_logs`：服务运行/
  业务日志（INT-81 统一卷）；`audio_uploads`：audio_service 数据面分片上传/合并
  共享目录（§7.1，多副本必须同卷）；`data_transfer_tmp`：网关↔task_service 导入导出
  ZIP 中转（INT-25，两容器同卷）。

## 已知边界

- **frontend 构建需前端专用 dockerignore**：根 `.dockerignore` 面向后端镜像瘦身
  （排除 `tests/`、`docs/` 等），`Dockerfile.frontend` 另用同目录
  `docker/Dockerfile.frontend.dockerignore` 接管前端构建上下文（BuildKit 对命名
  Dockerfile 取同目录 `<名>.dockerignore` 替代根忽略），只保留 `frontend-react/` 所需内容。
- **OSS presign 直传 URL 宿主侧需可达 `rustfs`**：容器内 `OSS_ENDPOINT=http://rustfs:9000`，
  presign 直传 URL 宿主为容器网络名 `rustfs`，宿主侧脚本/浏览器无法解析。冒烟脚本
  把 netloc 改写为 `127.0.0.1:9000` 并保留原 `Host: rustfs:9000` 头（S3 SigV4 签名
  覆盖 Host 头，改连接目标不改 Host 则签名仍有效）。部署建议：宿主 hosts 加
  `127.0.0.1 rustfs`（需管理员），或引入「公网 OSS 端点」配置分离两种 base URL。
- **演示前端 nginx 反代上游 IP 漂移（INT-2067，2026-10-27）**：演示双址
  `iat-react-frontend` / `iat-uxvue-frontend` 的 nginx 对 `api_gateway:5000` 启动期只解析
  一次并缓存 IP；`api_gateway` 容器被 recreate（重刷 15000 栈 / 重建网关）后 IP 变化，
  前端仍连旧 IP → 15173/16173 全 `/api` 502，需重启演示前端才恢复。
  `docker/nginx-frontend.conf` 已改 Docker 内嵌 DNS 动态解析（`resolver 127.0.0.11
  valid=30s` + 变量 `proxy_pass`，INT-2067 修复）：网关重建后 ≤30s 自动恢复，不再依赖
  手工重启。**部署流程建议**：重刷 15000 栈 / 重建网关后，顺带
  `docker restart iat-react-frontend iat-uxvue-frontend` 一次，让演示立即恢复（也适用于
  前端容器仍是旧镜像、尚未带动态解析配置的情况）。
- **测试栈 infra 复用容器栈后的隔离库预建**：compose postgres 占 5432 后宿主
  postgres 不再起（parallel_stack `_ensure_postgres` 探测到 5432 已监听即跳过）；
  并行隔离栈（服务仍宿主形态，端口 +1000）连接 127.0.0.1:5432 的隔离库
  `intelligent_audio_test_test`，需在容器 postgres 预建：
  `docker compose exec -T postgres psql -U intelligent_audio_test -d intelligent_audio_test -c "CREATE DATABASE intelligent_audio_test_test"`，
  再按 scripts/migrations/README.md 引导链对其建表/迁移。
- **device_service 物理设备链路**：容器内 adb/hdc 无法触达宿主 USB 实机
  （Linux 容器无宿主 USB 栈）。容器形态覆盖设备管理面全链路（CRUD/状态/
  告警）；E2E 物理链（真机放音/采集）验收时该服务可保留宿主形态例外
  （INT-272 卡面已论证，成员保留裁定权）。
  - **2026-10-23 实测（Windows + Docker Desktop/WSL2）**：usbipd-win
    5.3.0 经 `bind --force` + `attach --wsl` 已打通「宿主 USB → WSL2 VM →
    Docker 容器」链路，容器内可见 `/dev/bus/usb` 设备节点（一次性容器
    `--device /dev/bus/usb:/dev/bus/usb` 验证通过）。仍有两个缺口：
    ① 主 compose 的 e2e 服务曾挂 `devices: /dev/bus/usb:/dev/bus/usb`，2026-10-29 核实
    e2e 零硬件调用（设备操作 gRPC 委托宿主 device_service）后已删除，容器侧不再需要
    USB 直通；② 容器镜像仅装 adb、缺 hdc
    二进制（如 `Dockerfile.e2e_test_service` 的 apt 层只装 adb），鸿蒙链路
    （harmony_driver 调 `hdc`）容器内不可用——需把 Linux 版 hdc 补进相应镜像，
    或鸿蒙真机链路保留宿主形态。
- **mock_services**（INT-137/182）：仅联调/验收用、默认关闭，不进生产编排。
  需要时宿主形态直起（脚本自带 CLI，独立可运行）或按需补 profile。
- **audio 拆分后的物理放音链路**（2026-11 更新）：
  PyAudio/PortAudio 驱动需真实声卡（RME Fireface 802/UCX II 等专业 USB
  声卡）+ Windows COM/WASAPI（`audio_driver.py` 调 `ctypes.windll.ole32.
  CoInitializeEx`）。WSL2 VM 无音频栈（`/dev/snd` 为空，usbipd 无法转发
  音频类设备），容器内 PyAudio 拿不到宿主声卡——因此**硬件面 `audio_agent`
  固定跑执行机宿主**（`AUDIO_ROLE=agent`，gRPC 50052），**数据面
  `audio_service` 进容器**（`AUDIO_ROLE=server`，音频库/元数据/历史，不碰声卡）。
  容器内服务访问硬件面走 `host.docker.internal:50052`，访问数据面走
  `audio_service:50052`；混音已迁入 api_test_service 进程（`shared/audio_mix/`）。
- **混合部署形态（2026-11 更新）**：物理世界依赖的 e2e/device/audio_agent 默认全部
  跑宿主机——e2e 需与本机 USB/ADB/声卡同宿主排障，device_service（adb/hdc/USB/
  串口/hypium）与 audio_agent（声卡/WASAPI）必须宿主。其余业务服务
  （api_gateway/task/evaluation/report/algorithm/auth/api_test/audio_service/frontend）
  与基础设施（postgres/redis/rustfs）全容器化。容器内 api_gateway/task_service
  经 `host.docker.internal:50051` 调宿主 e2e；compose 的 e2e 服务已改为
  `profiles: ["container-e2e"]`，仅供隔离测试栈显式启用（`run_stack_iso.py`
  会自动带该 profile 并覆盖 `E2E_TEST_SERVICE_HOST=e2e_test_service`）。
  transfer_agent 未纳入 compose 编排（B 区实例需跨区网络部署），属编排缺口
  而非技术不可行。mock 四件套（mock_dut/mock_realtime/mock_eval/
  mock_third_party_eval）本就是真硬件替身，iso 栈已示范容器化。
- 宿主 e2e/audio_agent/device 由 `python stack.py up` 拉起（`status`/`health`/`down`
  同口径）；生产/验收形态一律 compose。
