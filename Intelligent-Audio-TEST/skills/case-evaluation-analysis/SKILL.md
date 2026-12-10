---
name: case-evaluation-analysis
description: >-
  用例评估质量结论：在单个用例评估完成后，基于维度得分、判分理由与报文，
  判定低分维度、判分理由与分数矛盾、疑似误判与同类异常模式，并给出复核建议。
  只做分析与建议，不改判分、不采纳/驳回复核。
  触发词：评估分析、质量分析、低分原因、判分矛盾、分数与理由不一致、疑似误判、
  维度异常、评估结论、AI 分析。
  不适用：执行层失败归因（case-execution-analysis）、任务级汇总
  （task-summary-analysis）、维度配置（evaluation-config）。
version: 1.0.0
owner: platform
allowed-tools:
  - report_query
  - task_diagnose
  - log_diagnose
  - tool_search
permissions:
  - task:read
  - report:read
  - log:read
budgets:
  maxToolCalls: 30
  maxTokens: 50000
---

# case-evaluation-analysis

用例**评估质量**结论。输入由分析服务装配；人工调用时用 `task_diagnose` /
`report_query` 按 `task_id` + `test_case_id` 取维度结果。

## 输入契约

| 字段 | 说明 |
|---|---|
| `task_id` / `test_case_id` | 归属 |
| `case` | 用例快照：名称、`algorithm_type`、评估维度配置 |
| `dimensions[]` | 维度结果：`dimension_name`、`score`、`dimension_value`、`evaluation_status`、判分理由、错误信息、轮次 |
| `messages` | 相关报文摘要（请求/响应文本、ASR/翻译文本），可缺失 |
| `logs` | 与评估阶段相关的日志行（已筛选、截断） |
| `stats` | 维度分数分布、同任务同维度均分 |

## 分析步骤

1. **低分定位**：列出显著低于该维度均分或低于阈值的维度，标注差距。
2. **一致性检查**：判分理由与分数是否同向；理由说「正确/完整」却给低分、
   或理由说「错误/缺失」却给高分，都要标为矛盾。
3. **证据核对**：理由引用的文本/报文是否真实存在；报文缺失时标 `data_incomplete`。
4. **模式归纳**：多个维度同时低分是否指向同一根因（算法、用例配置、数据质量）。
5. **给复核建议**：明确哪些维度值得人工复核，复核要看哪段报文。

## 输出契约

```json
{
  "schema_version": 1,
  "conclusion": "2-4 句质量结论",
  "severity": "info | warning | critical",
  "confidence": 0.0,
  "root_causes": [
    {"category": "algorithm | case_config | data_quality | scoring | unknown",
     "summary": "根因候选", "evidence": ["维度名/理由/报文片段"]}
  ],
  "anomalies": [
    {"type": "low_score | reason_score_conflict | missing_evidence | outlier",
     "subject": "dimension_name", "observed": "分数/理由", "baseline": "均分/阈值", "evidence": "引用"}
  ],
  "suggestions": [
    {"action": "人工复核 / 调整用例 / 检查算法", "reason": "为什么", "priority": "P0 | P1 | P2"}
  ],
  "facts": {"dimension_count": 0, "low_score_dimensions": [], "conflict_dimensions": []}
}
```

## 事实纪律

- 不复述无法从输入验证的判分内容；报文缺失时明确写「证据缺失」。
- 矛盾判定要给两侧原文：分数一侧、理由一侧。
- 不给出「应该得多少分」的具体数值，只给区间或方向。

## Gotchas

1. 维度分可能是负数或 0-5 之外区间，先看维度配置的区间再判高低。
2. 多轮用例按 `round_number` 区分，不要把不同轮次的分混在一起比较。
3. 同维度跨设备比较才有意义；单设备单轮不要直接判离群。
4. 判分理由是模型生成的，本身可能有幻觉；矛盾要指向「与文本/报文不符」。
5. 评估未完成或状态非 completed 时不要分析，直接标 `data_incomplete`。

## 验收

- [ ] 每个低分维度都给出对比基线（均分或阈值）；
- [ ] 矛盾项同时引用分数与理由原文；
- [ ] 报文缺失时明确标注，没有凭空评价；
- [ ] 没有给出具体应得分值；
- [ ] 复核建议指向具体维度与报文位置。
