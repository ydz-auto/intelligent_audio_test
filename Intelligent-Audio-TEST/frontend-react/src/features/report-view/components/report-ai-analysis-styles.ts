/**
 * 报告灵犀分析的展示样式（Shadow DOM 内注入）。
 *
 * 模型只输出语义片段（`.ra-report` + 约定的 class），排版由平台统一控制：
 * 颜色走平台语义 token（跟随主题与深浅色），避免每份 AI 报告样式各异/不可控。
 */
export const REPORT_AI_ANALYSIS_CSS = `
:host { display: block; }
.ra-report {
  font-family: inherit;
  color: var(--foreground);
  font-size: 14px;
  line-height: 1.7;
  padding: 28px 32px 36px;
  word-break: break-word;
}
.ra-report * { box-sizing: border-box; }
.dark .ra-report { color: var(--foreground); }
.ra-report h1 {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 650;
  letter-spacing: -0.01em;
}
.ra-report .ra-meta {
  margin: 0 0 22px;
  color: var(--muted-foreground);
  font-size: 12.5px;
  line-height: 1.6;
}
.ra-report h2 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 28px 0 12px;
  font-size: 15px;
  font-weight: 600;
}
.ra-report h2::before {
  content: '';
  width: 3px;
  height: 15px;
  border-radius: 2px;
  background: var(--primary);
}
.ra-report h3 {
  margin: 18px 0 8px;
  font-size: 13.5px;
  font-weight: 600;
}
.ra-report p { margin: 0 0 10px; }
/* 兼容历史整篇 HTML 输出（未按 class 契约）：语义分区保持基本间距 */
.ra-report section, .ra-report header { margin: 0 0 18px; }
.ra-report strong { font-weight: 600; }
.ra-report em { font-style: normal; color: var(--muted-foreground); }

/* 总体判定 */
.ra-report .ra-verdict {
  margin: 0 0 4px;
  padding: 16px 18px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--primary);
  border-radius: 12px;
  background: var(--card);
}
.ra-report .ra-verdict h2 { margin: 0 0 8px; }
.ra-report .ra-verdict h2::before { display: none; }
.ra-report .ra-verdict p:last-child { margin-bottom: 0; }

/* 指标卡 */
.ra-report .ra-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(176px, 1fr));
  gap: 12px;
  margin: 14px 0 6px;
}
.ra-report .ra-kpi {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--card);
}
.ra-report .ra-kpi-label {
  color: var(--muted-foreground);
  font-size: 12px;
  line-height: 1.5;
}
.ra-report .ra-kpi-value {
  margin: 6px 0 4px;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.25;
  font-variant-numeric: tabular-nums;
}
.ra-report .ra-kpi-note {
  color: var(--muted-foreground);
  font-size: 11.5px;
  line-height: 1.55;
}
.ra-report .ra-kpi--ok .ra-kpi-value { color: #047857; }
.dark .ra-report .ra-kpi--ok .ra-kpi-value { color: #34d399; }
.ra-report .ra-kpi--warn .ra-kpi-value { color: #b45309; }
.dark .ra-report .ra-kpi--warn .ra-kpi-value { color: #fbbf24; }
.ra-report .ra-kpi--risk .ra-kpi-value { color: var(--destructive); }

/* 严重度徽标 */
.ra-report .ra-sev {
  display: inline-flex;
  align-items: center;
  margin-right: 6px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.7;
}
.ra-report .ra-sev--critical {
  background: color-mix(in oklab, var(--destructive) 12%, transparent);
  color: var(--destructive);
}
.ra-report .ra-sev--warning { background: rgba(245, 158, 11, 0.14); color: #b45309; }
.dark .ra-report .ra-sev--warning { color: #fbbf24; }
.ra-report .ra-sev--info {
  background: color-mix(in oklab, var(--primary) 12%, transparent);
  color: var(--primary);
}

/* 列表 */
.ra-report .ra-list { margin: 0 0 12px; padding-left: 18px; }
.ra-report .ra-list li { margin-bottom: 6px; }
.ra-report .ra-list li::marker { color: var(--muted-foreground); }

/* 统计图（模型输出 data-chart 表格，平台渲染为条形图） */
.ra-report .ra-charts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 12px;
  margin: 6px 0 18px;
}
.ra-report .ra-charts .ra-chart { margin: 0; }
.ra-report .ra-chart {
  margin: 6px 0 18px;
  padding: 14px 16px 10px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--card);
}
.ra-report .ra-chart-title {
  margin: 0 0 12px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--foreground);
}
.ra-report .ra-bar-row {
  display: grid;
  grid-template-columns: minmax(76px, 132px) minmax(0, 1fr) minmax(44px, auto);
  align-items: center;
  gap: 10px;
  margin-bottom: 9px;
  font-size: 12.5px;
}
.ra-report .ra-bar-row:last-child { margin-bottom: 2px; }
.ra-report .ra-bar-label {
  overflow: hidden;
  color: var(--muted-foreground);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ra-report .ra-bar-track {
  display: block;
  height: 10px;
  /* 轨道内留 2px 内边距：最长条也不贴边，避免看起来被裁断 */
  padding: 2px;
  border-radius: 999px;
  overflow: hidden;
  background: color-mix(in oklab, var(--foreground) 12%, transparent);
}
.ra-report .ra-bar-fill {
  display: block;
  height: 100%;
  min-width: 2px;
  border-radius: 999px;
  background: linear-gradient(
    90deg,
    var(--primary),
    color-mix(in oklab, var(--primary) 55%, #a78bfa)
  );
}
.ra-report .ra-bar-value {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  text-align: right;
}

/* 表格 */
.ra-report table {
  width: 100%;
  margin: 8px 0 14px;
  border-collapse: collapse;
  font-size: 12.5px;
}
.ra-report th,
.ra-report td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
}
.ra-report th {
  background: color-mix(in oklab, var(--muted) 55%, transparent);
  color: var(--muted-foreground);
  font-weight: 600;
}
.ra-report tbody tr:last-child td { border-bottom: 0; }

/* 口径说明 */
.ra-report .ra-callout {
  margin-top: 22px;
  padding: 12px 14px;
  border: 1px dashed var(--border);
  border-radius: 10px;
  color: var(--muted-foreground);
  font-size: 12.5px;
  line-height: 1.65;
}
.ra-report .ra-callout p:last-child { margin-bottom: 0; }

.ra-report code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.ra-report a { color: var(--primary); text-decoration: none; }
.ra-report a:hover { text-decoration: underline; }
.ra-report img { max-width: 100%; height: auto; }
`
