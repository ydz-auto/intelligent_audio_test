---
name: report-analysis
description: >-
  报告级灵犀分析：读取任务报告/对比报告的统计数据与异常用例，输出一份自包含的
  HTML 分析报告（结论、关键指标、风险与异常、行动建议），用于报告页优先展示。
  只做分析与呈现，不改报告数据、不生成用例、不发起测试。
  触发词：报告分析、报告总结、AI 报告、HTML 分析报告、灵犀分析、报告结论。
  不适用：单用例执行失败归因（case-execution-analysis）、单用例质量结论
  （case-evaluation-analysis）、任务级总结（task-summary-analysis）。
version: 1.0.0
owner: platform
allowed-tools:
  - report_query
  - report_compare
  - task_diagnose
  - log_diagnose
permissions:
  - report:read
  - task:read
  - log:read
budgets:
  maxToolCalls: 0
  maxTokens: 40000
---

# report-analysis

报告页的**灵犀分析**：把当前报告（任务报告 / 对比报告）的统计数据加工成一份可直接
在报告页优先展示的 HTML 分析报告。

## 输入契约

调用方一次性给全上下文（无需再调工具，`maxToolCalls: 0`）：

| 字段 | 说明 |
|---|---|
| `report_type` | `standard` 任务报告 / `comparison` 对比报告 |
| `name` | 报告名称 |
| `algorithm_types` | 报告涉及的算法类型（`voice_llm` / `asr` / `translation`；多算法报告为并集）。用于命中本 Skill 的算法 profile，决定报告关注点与指标取舍 |
| `task` | 任务名、算法、设备类型、状态、用例数、起止时间（对比报告为各任务摘要） |
| `summary` | 报告统计：用例总数、完成/失败/停止数、通过率；`all_metrics`（维度定义：名称/单位/统计方式/父子关系）、`metric_data`（**全量聚合**的按资源取值，形如 `{资源: {维度: 数值}}`）、`case_type_stats`（按用例类型聚合，同形）、`case_categories` / `all_case_tags`（分类与标签清单）、`resources` / `resource_headers`（资源清单）。逐用例明细 `raw_data` 不会传入 |
| `cases[]` | 异常用例抽样：用例名、执行/评估状态、失败摘要、关键指标（**仅用于「需关注用例」；抽样值不得当作总体指标或图表数据**） |
| `analysis` | 报告已有的人工/自动结论文本（可缺失） |

> 算法 profile：`references/<algorithm_type>.md` 会随提示词自动追加，未命中时用
> `references/_default.md`。profile 只规定「这类算法报告看什么指标、怎么定级」，
> 不改变下面的 HTML 输出结构。
>
> **统计口径（硬约束）**：指标卡、总体判定、统计图只能取 `summary` 的**全量聚合值**
> （总量统计、`metric_data`、`case_type_stats`）；`cases[]` 是异常优先抽样，
> 只能出现在「需关注用例」，**不得**把个案数值写成总体指标或图表数据。
> 聚合值缺失时写「本次未采集」，不要退回用抽样值替代。

## 分析步骤

1. **总体判定**：一句话结论（可验收 / 有条件验收 / 不可验收 / 数据不足）+ 依据。
2. **关键指标**：通过率、用例规模、主要指标的实测值与离散程度；与任务目标对照。
3. **风险与异常**：失败集中点（设备/接口/用例类型/指标维度）、指标异常值、数据缺失。
4. **行动建议**：按 P0/P1/P2 给出先修什么、先回归什么（给出可执行的筛选口径）。
5. **数据口径**：说明本次统计范围（用例数、结果条数、是否含停止用例）。

## 输出契约

- **只输出一段 HTML 片段**（不要 `<!DOCTYPE>` / `<html>` / `<head>` / `<body>`），
  最外层固定为 `<div class="ra-report">…</div>`，不带任何解释性文字、不带 Markdown 围栏。
- **不要写 `<style>`**：平台已内置排版与主题样式，只按下面的 class 契约给结构。
  允许 `<table>/<ul>/<ol>/<strong>/<code>` 等语义标签。
- 禁止 `<script>`、外链（CDN/字体/图片）、内联事件；中文文案。

固定骨架（按数据删减区块，不留空占位）：

```html
<div class="ra-report">
  <h1>报告名 · 灵犀分析</h1>
  <p class="ra-meta">任务/被测资源 · 用例数 · 轮次数 · 评估时间</p>

  <section class="ra-verdict">
    <h2>总体判定</h2>
    <p>可验收 / 有条件验收 / 不可验收 / 数据不足 + 一句依据</p>
  </section>

  <h2>关键指标</h2>
  <div class="ra-kpis">
    <div class="ra-kpi ra-kpi--ok|ra-kpi--warn|ra-kpi--risk">
      <div class="ra-kpi-label">指标名</div>
      <div class="ra-kpi-value">值 + 单位</div>
      <div class="ra-kpi-note">口径（分子/分母、是否抽样）</div>
    </div>
    <!-- 4~8 张，按重要性排序 -->
  </div>

  <h2>分布与对比</h2>
  <table class="ra-chart" data-chart="bar" data-title="接管时延（按资源，ms）">
    <thead><tr><th>资源</th><th>接管时延(ms)</th></tr></thead>
    <tbody>
      <tr><td>1-yibu</td><td>1755</td></tr>
      <tr><td>3-volcengine</td><td>2785</td></tr>
    </tbody>
  </table>
  <!-- 3~6 张统计图（按维度组，每组一张）；没有可比较数据时整段省略 -->

  <h2>风险与异常</h2>
  <ul class="ra-list">
    <li><span class="ra-sev ra-sev--critical|ra-sev--warning|ra-sev--info">严重/注意/提示</span>问题 + 证据</li>
  </ul>

  <h2>行动建议</h2>
  <ol class="ra-list">
    <li>先修什么 / 先回归什么（给筛选口径）</li>
  </ol>

  <div class="ra-callout">数据口径：统计范围、缺失维度、抽样说明</div>
</div>
```

- 需要对比多个资源/算法时用 `<table>`（表头用 `<th>`），不要手写列宽与配色。
- 指标卡值不超过 2 行；长结论放正文，不塞进卡片。
- 每张 `.ra-kpi` 必须写完整（`label` / `value` / `note` 三个 `div` 全部闭合）再写下一张，
  不要漏 `</div>`（漏闭合会导致卡片嵌套）。

### 统计图（表格 → 平台条形图）

- 图表用普通表格表达：`<table class="ra-chart" data-chart="bar" data-title="标题">`，
  `<thead>` 固定两列（标签列 / 数值列），`<tbody>` 每行一个条目，数值列只放「数字 + 单位」。
- 平台会把这类表格渲染成条形图（自动配色与宽度），所以**不要**自己画 SVG/CSS 图。
- 触发条件：输入里有可比较的**聚合值**——`summary.metric_data`（同一指标多资源）、
  `summary.case_type_stats`（同一指标多分类）、区间/分桶分布。
- 维度多时按维度组分别出图：**3~6 张**，每组一张（如「话轮接管」「打断与恢复」「拒识」
  「环境理解」「时延」），每张 2~6 行，按重要性排序；不要只给 1~2 张就收尾。
- 单张图只放同一单位/同一口径的指标；单位不同（% / ms / 分）拆成不同图。
- 不要用 `cases[]` 的个案数值画图（那是抽样，不是总体）。
- 没有可信/完整数据就不画图（不要为了好看编造），在正文写「本次未采集」。
- 只有单一数值（如整体通过率）不要做成图，放指标卡即可。

## 事实纪律

- 指标卡与统计图只取 `summary` 的聚合值（总量、`metric_data`、`case_type_stats`）；
  `cases[]` 只能举「需关注用例」，不得把个案值当总体指标。
- `unit='%'` 的维度在输入里**已经是百分数（0~100）**（如 71.95），直接引用，
  不要再 ×100 或 ÷100；分子/分母口径见 `all_metrics[].statistic_method`。
- 所有数字必须能在输入 `summary` 中找到，不得自行推算后当事实陈述。
- 输入缺失的维度明确写「本次未采集」，不要编造趋势或基线。
- 结论与建议要能追溯到具体指标或用例；不使用「应该没问题」这类表述。

## Gotchas

1. 对比报告的 `task` 是多任务摘要，结论要按任务分组，不要用总体通过率掩盖单任务全失败。
2. `cases` 是抽样（异常优先），不是全量；不要把抽样数当作用例总数，也不要用抽样值
   替代 `summary` 的总体指标/图表数据。
3. 小样本（用例数少）不要给强结论，判定用「数据不足」。
4. 已停止/未完成的任务只分析已完成部分，并写明未覆盖范围。
5. 报告可能已有 `analysis` 文本，可引用但需独立判断，不盲目照抄。
6. 多算法报告：按 `algorithm_types` 分别套对应 profile 的关注点（如 ASR 看准确率、
   translation 看质量指标与时延、voice_llm 看轮次与接管），指标卡按算法分组，不要混算。
7. 未命中的算法类型按 `_default` 处理，并在数据口径里写明「该算法无专用指标口径」。

## 验收

- [ ] 输出是单个 `<div class="ra-report">` 片段，无代码围栏、无 `<style>`、无 `<script>`、无外链资源；
- [ ] 含总体判定、关键指标、风险与异常、行动建议四段；
- [ ] 所有数字可在输入中找到；
- [ ] 缺失维度已显式标注「本次未采集」；
- [ ] 指标卡/图表数值取自 `summary` 聚合值（总量、`metric_data`、`case_type_stats`），未使用 `cases` 抽样值；
- [ ] 有可比较数值时按维度组给出 3~6 张 `data-chart="bar"` 统计图（标签 + 数值两列，数值来自聚合值）；
- [ ] 行动建议给出可执行的筛选口径或优先顺序。
