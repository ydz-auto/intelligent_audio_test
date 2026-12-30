# tests/api 实机 API 用例

默认全部 skip；显式 `RUN_LIVE_STACK=1` 才纳入，且必须指向已切隔离测试库
`intelligent_audio_test_test` 的实机栈（`/health.database` 门禁，INT-246）。

## 运行

推荐用 Docker 隔离栈（不触碰现役栈）：

```bash
python docker/run_stack_iso.py up --name qa-api-iso --offset <空闲段> --auth-mode dev
python docker/run_stack_iso.py env --name qa-api-iso   # 导出 API/HEALTH/DATABASE 等环境变量

export API_BASE_URL=http://127.0.0.1:<gateway>/api/v1
export HEALTH_URL=http://127.0.0.1:<gateway>/health
export DATABASE_URL=postgresql://intelligent_audio_test:intelligent_audio_test666@127.0.0.1:<postgres>/intelligent_audio_test_test
export DEV_DEFAULT_USERNAME=admin DEV_DEFAULT_PASSWORD=admin123   # AUTH_MODE=dev 自动登录所需
export STORAGE_LOCAL_HOST_DIR=<宿主机绝对目录> LOCAL_STORAGE_ROOT=<同一绝对目录>
export OSS_PUBLIC_ENDPOINT=http://127.0.0.1:<rustfs 宿主口>
export REDIS_URL=redis://127.0.0.1:<redis 宿主口>                  # 实时通信转发用例
export SOCKETIO_URL=http://127.0.0.1:<gateway> E2E_TEST_HTTP_URL=http://127.0.0.1:<e2e http 口>
export RUN_LIVE_STACK=1

python -m pytest tests/api -q --tb=short
python docker/run_stack_iso.py down --name qa-api-iso -v --yes   # 测后清理
```

## 认证门控

- `tests/api/conftest.py` 先调 `/auth/mode`：`off` 不登录；`prod`/非法模式直接 fail；
  `dev` 仅允许隔离库栈，凭据只取显式参数或 `DEV_DEFAULT_USERNAME` /
  `DEV_DEFAULT_PASSWORD`（无弱口令回退），登录失败显式 fail。

## 样例音频夹具

`sample_audio_files` 不再依赖未入库的 `doc/voice_llm/样例/*.wav`：仓库已跟踪
素材齐全时复用，否则在会话临时目录（`tmp_path_factory`）用代码生成 3 个合法
24kHz/mono/s16 WAV；`unified_rounds` 仍读取已跟踪的 `doc/voice_llm/样例/样例.json`。
缺失素材不再 skip 掉上传/E2E/INT-321 用例。

## 已知不覆盖范围（隔离栈）

- **D 类（device_service 自有域写路径）**：当前 compose 编排中**没有
  device_service 容器**，gateway 对 `/api/v1/laboratories`、`/api/v1/test-devices`、
  `/api/v1/playback-devices` 的相关路由经 `host.docker.internal:50053` 打到宿主
  device_service（其 DB 连接不在隔离栈 postgres 上）；而任务创建的 `lab_ids`
  校验（`api_gateway/application/services/task/task_command_service.py`）直读网关
  自身连接的隔离库 `laboratories` 表，两侧口径不一致。因此
  `test_int540_task_lab_live.py` 在隔离栈不覆盖实验室写入/校验链（会报
  「实验室不存在或已删除」/ validate false），`test_int321_walkthrough_live.py`
  的 `int321_infra` 也可能因宿主 device_service 已有同名播放设备而 400 重复；
  这些需在带 device_service 容器且同库的栈上验证。
- **真实设备专属链路**：`test_int321_walkthrough_live.py` 的 A 段需在线
  HarmonyOS 真机与 RME 播放通道；`test_e2e_full_chain.py` 需真实 E2E 设备链。
  隔离栈无对应硬件时会在执行阶段失败（不再因样例 WAV 缺失在 fixture 层 skip）。
- `test_realtime_communication.py` 的 `api_test_service` 探针需按宿主机发布口
  配置 `API_TEST_HTTP_URL`；compose 未发布该端口时用例显式 skip。

## 其余已知项

- 新增设备/评估维度/用例必须携带算法关联字段：
  `supported_algorithms`（设备）、`associated_algorithms`（评估主维度）、
  `algorithm_type`（用例），值需为 `algorithm_definitions` 中存在的类型
  （隔离库默认种子 `voice_llm`）。
