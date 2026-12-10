---
name: task-summary-analysis
description: >-
  任务级测试总结：在任务执行与评估全部收敛后，汇总失败分布、维度均分与趋势、
  异常用例清单、复现与优化建议，输出可直接用于汇报与验收决策的结论。
  只做总结与建议，不改任务、不生成/修改报告。
  触发词：任务总结、任务分析、整体结论、失败分布、维度趋势、复现建议、
  回归建议、测试总结、汇报结论、AI 分析。
  不适用：单用例执行失败归因（case-execution-analysis）、单用例质量结论
  （case-evaluation-analysis）、报告生成（report-studio）。
version: 1.0.0
owner: platform
allowed-tools:
  - report_query
  - report_compare
  - task_diagnose
  - log_diagnose
  - tool_search
permissions:
  - task:read
  - report:read
  - log:read
budgets:
  maxToolCalls: 30
  maxTokens: 60000
---

# task-summary-analysis

任务**整体总结**。输入由分析服务在 `TASK_COMPLETED` 后装配；人工调用时用
`task_diagnose` / `report_query` / `report_compare` 取数。

## 输入契约

| 字段 | 说明 |
|---|---|
| `task` | 任务名称、算法、目标模式、并发、时间窗、状态 |
| `stats` | 用例总数、通过/失败/停止数、通过率、平均分、耗时 |
| `case_summaries[]` | 每个用例：状态、失败设备/接口数、主要失败类型、维度均分 |
| `dimension_stats[]` | 每个维度：均分、最低分用例、分布（可选） |
| `failed_cases[]` | 失败用例清单与主要错误摘要 |
| `case_analyses` | 已完成的用例级分析结论（可缺失，不得等待） |
| `baseline` | 上次同类任务指标（可选，缺失时不做趋势） |

## 分析步骤

1. **总体判定**：先给任务结论（可验收 / 有条件验收 / 不可验收）与一句依据。
2. **失败分布**：按设备、接口、算法、用例类型、时间窗聚合失败，找出集中点。
3. **维度趋势**：对比基线，标注显著下降/上升的维度与最差用例。
4. **关联归因**：把失败分布与用例级分析结论（若有）、日志线索关联；没有
   用例分析时只基于统计与错误摘要，不臆测细节。
5. **行动建议**：复现步骤、优先修复项、回归范围（先跑哪些用例）。

## 输出契约

```json
{
  "schema_version": 1,
  "conclusion": "3-6 句任务结论，含验收建议",
  "severity": "info | warning | critical",
  "confidence": 0.0,
  "verdict": "accept | accept_with_risk | reject | insufficient_data",
  "root_causes": [
    {"category": "env | device | case_config | algorithm | product | data_incomplete | unknown",
     "summary": "主要问题", "evidence": ["统计值/用例名/日志引用"]}
  ],
  "anomalies": [
    {"type": "failure_cluster | dimension_drop | latency_outlier | data_gap",
     "subject": "设备/维度/用例类型", "observed": "实测", "baseline": "对比", "evidence": "引用"}
  ],
  "suggestions": [
    {"action": "先修复什么 / 先回归什么", "reason": "为什么", "priority": "P0 | P1 | P2"}
  ],
  "facts": {"total_cases": 0, "passed": 0, "failed": 0, "pass_rate": 0.0,
            "algorithms": [], "failed_case_names": []}
}
```

## 事实纪律

- 所有数字来自 `stats` 或 `case_summaries`，不得自行推算后当事实陈述。
- 基线缺失时明确写「无历史基线，本次不做趋势判断」。
- 验收建议必须说明依据与风险，不用「应该没问题」这类表述。
- 用例级分析缺失时不影响总结，但要在结论中说明覆盖情况。

## Gotchas

1. 任务级分析不等用例级 LLM 分析；缺失属正常，不要因此判「数据不足」。
2. 通过率口径按平台统计（completed / total），失败与停止分开计数。
3. 多算法任务要分别给结论，不要用总体通过率掩盖某一算法的全失败。
4. 小样本（用例数很少）时避免给强结论，标 `insufficient_data`。
5. 已停止的任务只总结已完成部分，并明确说明未执行范围。

## 验收

- [ ] 结论包含验收建议或明确的数据不足判定；
- [ ] 失败分布按维度聚合，不是罗列全部失败用例；
- [ ] 所有数字可在输入中找到；
- [ ] 无基线时没有编造趋势；
- [ ] 回归建议给出具体用例范围或筛选条件。
