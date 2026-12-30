# Seed Realtime（豆包 Doubao-Seed-Realtime-1.0）厂商适配器设计

> 日期：2026-12-02 ｜ 状态：已按《接入指南》收敛为「适配器 + 约 5 行注册 + 纯配置」，单测通过，待部署
> 范围裁定（用户 2026-12-02）：不改执行器 / 持久化 / 统计报表代码；此前拟议的
> APIUsageStats 表 + 仓储累计 + 执行器用量合并方案已全部回退（git restore）。
> 背景：平台 API id=1（yibu 网关，wss://vip.yibuapi.com:8082/api/v3/realtime?model=doubao-seed-realtime-1.0）
> 配置已就绪（meta.first_frame=session.create 模板），但冒烟任务 484 实证执行失败：
> `ConnectionError: Realtime 会话配置未确认（session.updated 超时）`。

## 1. 问题与根因

平台 RealtimeWSClient 防腐层按 **OpenAI Realtime（beta 事件名）** 归一化：

| 环节 | 平台现状 | Seed 网关实际（协议 1.3.0.0，官方文档实证） |
|---|---|---|
| 会话确认 | `pre_process` 只等 `session.updated` | `session.create` → **`session.created`** |
| 音频流 | 映射 `response.audio.delta` | **`response.output_audio.delta`**（delta=base64 PCM） |
| 音频结束 | `response.audio.done` / `response.done` | `response.output_audio.done` / `response.done` ✓ |
| 文本流 | `response.text.delta/done` | **`response.output_text.delta/done`** |
| 打断取消 | `response.cancelled`（双 l） | **`response.canceled`**（单 l） |
| 用户开口 | `input_audio_buffer.speech_started` | **`conversation.item.input_audio_transcription.started`**（ASR 首字） |
| 用户停口 | `input_audio_buffer.speech_stopped` | `conversation.item.input_audio_transcription.completed` |

根因：事件方言差异，纯配置（first_frame/audio_frame 模板）无法覆盖确认事件与下行映射。

## 2. 方案（接入指南_RealtimeAPI测试 §2.3 落点）

新增品牌适配器 `DoubaoSeedRealtimeAdapter`，注册键 `(REALTIME, DOUBAO_SEED)`：

1. **枚举 + 映射（约 5 行）**
   - `AdapterVendor.DOUBAO_SEED='doubao_seed'`；`VendorAdapterType.DOUBAO_SEED` / `DOUBAO_SEED_REALTIME`
   - `registry._FLAT_KEY_DIMENSIONS` 两键 → `(REALTIME, DOUBAO_SEED)`
2. **传输子类 `SeedRealtimeWSClient(RealtimeWSClient)`**（关键：别名必须发生在
   `_parse_event` 之前，音频累计/首帧延迟/barge-in 状态副作用都在基类 `_parse_event` 内）
   - `_parse_event`：先按别名表把 seed 事件名改写为 OpenAI 等价名，再交基类归一化
   - `pre_process`：确认事件接受 `session.created` **或** `session.updated`
3. **适配器 `_build_client` 覆写**：构造 `SeedRealtimeWSClient`，其余生命周期/
   密钥池轮换/代理/同形方法面全部继承 `RealtimeAdapterBase`，执行器零改动。
4. **分发配置**：`apis.meta.vendor_adapter='doubao_seed'`（扁平键，经
   `resolve_for(REALTIME, …)` 严格分发；**不是** vendor 列）。

### 用量统计（token / 消耗时长 / 请求次数）— 零平台代码改动

采集在适配器内部完成，落库走既有「参数配置」输出声明（field_path 配置驱动）：

1. **采集**：`SeedRealtimeWSClient._parse_event` 截获 `response.done`，累加
   `response.usage.duration_details.{audio_duration_ms,vision_duration_ms}`、
   计 `response_count`，原始 usage 全量留档 `details`（网关若透传 token 等
   字段一并保留，不猜测字段名）；每轮 `reset_round_state` 清零，轮次口径。
2. **透出**：client `output` 附 `usage` 子字典 + 适配器 `output` 附
   `api_key_tail`（本会话密钥末 4 位，零明文）。基类 `RealtimeAdapterBase.output`
   直接透传 client.output，执行器零改动。
3. **落库（纯配置）**：执行器 `_collect_eval_fields` → `collect_round_eval_fields`
   按算法输出声明 `field_path`（支持 `a.b[0].c` 嵌套路径）提取进 `rounds[i].output`。
   在「设备管理 → 测试 API → 参数配置」为 voice_llm 增加本 API 输出声明：

| param_code | field_path | 含义 |
|---|---|---|
| seed_audio_duration_ms | `usage.audio_duration_ms` | 本轮音频计费毫秒 |
| seed_vision_duration_ms | `usage.vision_duration_ms` | 本轮视觉计费毫秒 |
| seed_response_count | `usage.response_count` | 本轮 response 次数 |
| seed_usage_details | `usage.details` | 原始 usage 留档（含 token 透传） |
| seed_api_key_tail | `api_key_tail` | 本会话密钥尾号 |

4. **汇总口径**：总消耗时长 = Σ 各轮 audio_duration_ms（网关按 WS 会话计费，
   秒 = ceil(ms/1000)）；总请求次数 = Σ response_count；均可从任务报告
   `rounds[i].output` 直接求和，无需新增统计表。

### 别名表

```
response.output_audio.delta                        → response.audio.delta
response.output_text.delta                         → response.text.delta
response.output_text.done                          → response.text.done
response.canceled                                  → response.cancelled
conversation.item.input_audio_transcription.started   → input_audio_buffer.speech_started
conversation.item.input_audio_transcription.completed → input_audio_buffer.speech_stopped
```

`response.output_audio.done` **不做别名**（透传记录）：网关 response.done（携带
usage）晚于 audio.done 约 1s，完成判定只由 response.done 驱动，轮次边界与网关
响应生命周期对齐（本地多轮实证：沿用 audio.done 完成会让迟到 done 误判下一轮
完成，级联错位并触发网关断连）。

### 全双工上行保活（本地多轮实证新增）

网关服务端 VAD 依赖持续上行音频判定说话结束；平台执行器 commit 后停发音频，
网关永远等不到尾随静音 → 不触发回复。传输层内置静音保活线程：会话确认后启动，
按 chunk 间隔发全零 PCM append，真实推流期间自动让位（1.5×chunk 间隔判定），
发送加 RLock 与执行线程串行化，close 时停止。

`response.created` / `response.output_audio.started` / ASR delta 等无平台对应帧类型，
透传记录进 event_log，不影响状态机（完成判定仍由 `response.done`→AI_AUDIO_DONE 驱动）。

## 3. 改动清单

| 文件 | 改动 |
|---|---|
| `shared/models/common_enums.py` | AdapterVendor / VendorAdapterType 新增成员 |
| `api_test_service/infrastructure/adapters/registry.py` | _FLAT_KEY_DIMENSIONS 两行 |
| `api_test_service/infrastructure/adapters/realtime/doubao_seed/{__init__,v1/__init__}.py` | 新增：传输子类 + 品牌适配器 |
| `api_test_service/infrastructure/adapters/__init__.py` | 注册导入一行 |
| `tests/unit/realtime/test_seed_realtime_adapter.py` | 新增：注册分发 / 生命周期 / 别名归一化 / 打断 / 确认事件 |

## 4. 验证

1. 单测（2026-12-02 已跑）：`test_seed_realtime_adapter.py` 17 项全过（注册分发 /
   别名归一化 / session.created 确认 / 生命周期 / 打断）；连同
   `test_int497_realtime_adapter_base.py` / `test_int61_realtime_ws_client.py` /
   `test_int497_registry_isomorphic.py` 共 **80 passed**，存量零回归。
2. 部署后配置 `meta.vendor_adapter='doubao_seed'`，重跑冒烟任务 484 验证闭环。
3. 参数配置页签补上表输出声明后，核对 `rounds[i].output` 携带用量字段。

## 5. 风险与边界

- 别名表只覆盖 1.3.0.0 文档事件；网关若透传其他方言需扩表（透传事件不报错，仅不归一化）。
- ASR `transcription.started` 作为 user_speech_started 代理信号：与 OpenAI VAD 同语义
  （正常轮用户先说话也会置 barge_in_detected，评估仅打断轮消费，与现网行为一致）。
- 不改变执行器/轮次编排/评估口径；未配置 vendor_adapter 的存量 API 走默认传输，零回归。
