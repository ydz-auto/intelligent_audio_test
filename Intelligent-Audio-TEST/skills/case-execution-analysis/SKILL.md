---
name: case-execution-analysis
description: >-
  用例执行层异常归因：在单个用例执行完成后，基于执行结果、算法结果与日志，
  判定失败类型（超时 / 错误码 / 空响应 / 断联 / 抓取不完整 / 响应时间离群），
  给出根因线索、注意事项与下一步动作建议。只做分析与建议，不改任务、不改用例、
  不触发重跑。
  触发词：执行分析、失败归因、用例为什么失败、执行异常、超时分析、空响应、
  断联、抓取不完整、响应时间异常、AI 分析、执行结果分析。
  不适用：评估维度判分与质量结论（case-evaluation-analysis）、任务级汇总
  （task-summary-analysis）、直接查询日志（log-diagnostics）。
version: 1.0.0
owner: platform
allowed-tools:
  - task_diagnose
  - log_diagnose
  - tool_search
permissions:
  - task:read
  - log:read
budgets:
  maxToolCalls: 30
  maxTokens: 50000
---

# case-execution-analysis

用例**执行层**异常归因。输入由分析服务按任务勾选自动装配；人工在 Agent 工作台
调用时，用 `task_diagnose` / `log_diagnose` 按 `task_id` + `test_case_id` 取数。

## 输入契约

调用方必须提供（缺失项按「缺失」处理，不得推测）：

| 字段 | 说明 |
|---|---|
| `task_id` / `test_case_id` | 归属 |
| `case` | 用例快照：名称、`algorithm_type`、用例配置要点 |
| `results[]` | 该用例全部结果：`device_id` 或 `api_id`、`execution_status`、`response_time`、`error_message`、`algorithm_result` 摘要、ASR/翻译等文本摘要 |
| `logs` | 已按时间窗与级别筛选、去重、截断的日志行（含 `level` / `module` / `time` / `content`） |
| `logs_source` | `db`=数据库日志行、`file`=业务日志文件兜底、`none`=两种来源都没有 |
| `stats` | 该用例结果数、失败数、响应时间分布（min/median/max） |

## 分析步骤

1. **先归类**每个非成功结果：超时、错误码、空响应/空结果、连接失败/断联、
   抓取不完整（字段缺失、音频缺失、长度异常）、响应时间离群、其它。
2. **横向对比**：同一用例多设备/多 API 之间是否只有个别失败；失败是否集中在
   同一时间窗、同一设备、同一接口。
3. **对照算法 profile**：按 `algorithm_type` 读取对应 `references/<type>.md`，
   缺失时用 `references/_default.md`，按其中关注点检查算法结果。
4. **交叉日志**：只引用与失败时间窗、设备、模块相关的日志行；把「日志证据」
   与「推断」分开。
5. **给结论**：根因候选按置信度排序；无法判定时明确写「证据不足」，并给出
   下一步取数动作（要查哪个时间窗、哪个模块的日志、哪台设备）。

## 输出契约

只输出一个 JSON 对象，不要输出额外说明：

```json
{
  "schema_version": 1,
  "conclusion": "2-4 句结论，先给判定，再给依据",
  "severity": "info | warning | critical",
  "confidence": 0.0,
  "root_causes": [
    {"category": "env | device | case_config | algorithm | product | data_incomplete | unknown",
     "summary": "一句话根因候选", "evidence": ["来自输入的日志行/结果字段"]}
  ],
  "anomalies": [
    {"type": "timeout | error_code | empty_response | disconnect | incomplete_capture | latency_outlier",
     "subject": "device_id / api_id", "observed": "实测值", "baseline": "对比基线", "evidence": "引用"}
  ],
  "suggestions": [
    {"action": "可执行动作", "reason": "为什么", "priority": "P0 | P1 | P2"}
  ],
  "facts": {"total_results": 0, "failed_results": 0, "devices": [], "algorithms": []}
}
```

## 事实纪律

- `evidence` 必须是输入里真实存在的日志内容或结果字段值，不得改写、拼接、编造。
- 区分「事实」（实测值、日志原文）与「推断」（根因候选）；推断必须给置信度。
- 空数据不等于正常：没有结果、没有日志时要写 `data_incomplete` 并说明缺什么。
- 不评价评估分数（执行阶段可能还没有评估结果）。

## 算法 profile

`references/<algorithm_type>.md` 存在则使用，否则 `references/_default.md`。
profile 只补充该算法的关注点与常见失败模式，输出结构必须与本 Skill 一致。

## Gotchas

1. 用例执行完成时评估可能尚未开始，**不要引用评估分数**，也不要把「未评估」
   当成失败。
2. `response_time` 离群要先看同用例其它设备，再看同设备历史；单点高不等于异常。
3. 「空响应」与「抓取不完整」不同：前者没有返回，后者返回了但字段/音频缺失。
4. 日志可能被截断，只能基于样本下结论；引用数量时说明是样本数。
5. 失败用例行可能已被标记终态但结果迟到，结论里要带上结果时间窗。
6. `logs_source` 必须如实转述：`none` 才是「没有日志」；`db` / `file` 是
   取到日志的来源，不能只看 `logs` 数组为空就断言「没有日志」。
7. **音频字节数先做一致性换算再下结论**：`output_audio_size` 与
   `timeline.rounds[].ai_start_ms/ai_end_ms` 对照——
   字节数 ≈ (ai_end_ms - ai_start_ms) × ai_output_rate × 2 / 1000 时，
   说明落盘完整，音频过短应归因上游（TTS/流式输出），不是「保存截断」；
   只有两者对不上，才怀疑落盘/传输截断。

## 验收

- [ ] 每个根因都带 `evidence`，且内容可在输入中逐条找到；
- [ ] 事实与推断分开，推断有 `confidence`；
- [ ] 没有引用评估维度分数；
- [ ] 数据不足时明确写 `data_incomplete` 与缺失项；
- [ ] `logs_source=none` 时才写「没有日志」；
- [ ] 音频大小异常时已做「字节数 ↔ timeline 时长」一致性换算，结论指向正确环节；
- [ ] 建议动作可执行（重跑 / 查网络 / 改用例参数），没有越权写操作。
