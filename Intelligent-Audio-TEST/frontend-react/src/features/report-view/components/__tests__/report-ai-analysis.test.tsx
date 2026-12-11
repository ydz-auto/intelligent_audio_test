/**
 * 报告灵犀分析视图测试：
 * - 有 HTML 结果时优先展示分析（Shadow DOM 隔离渲染），并提供「查看详细数据」回调；
 * - 生成中/失败给出可读状态与切回详细数据的出口。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { ReportDetailData, ReportSummary } from '@/domain/models/report'
import { ReportAiAnalysis } from '../report-ai-analysis'

function makeReport(overrides: Partial<ReportDetailData> = {}): ReportDetailData {
  return {
    id: 1,
    name: '任务报告_回归',
    type: 'task',
    task_name: '回归任务',
    summary: { total_cases: 10 } as unknown as ReportSummary,
    status: 'published',
    created_at: '2026-12-11 10:00:00',
    ...overrides,
  }
}

const HTML_DOC = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<style>body { background: #fff; color: #111; } .verdict { color: #b91c1c; }</style></head>
<body><section class="verdict">总体判定：不可验收</section><p>通过率 0%，4 轮全部失败。</p></body></html>`

function renderAnalysis(report: ReportDetailData, onShowDetails = vi.fn()) {
  render(
    <ReportAiAnalysis
      report={report}
      onShowDetails={onShowDetails}
      onBack={vi.fn()}
      backLabel='返回'
    />
  )
  return { onShowDetails }
}

describe('ReportAiAnalysis 报告灵犀分析视图', () => {
  it('completed：渲染分析 HTML（平台样式注入 Shadow DOM）并显示模型', () => {
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({
          ai_analysis: {
            status: 'completed',
            html: HTML_DOC,
            model: 'volcengine/deepseek',
          },
        })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    expect(screen.getByText('灵犀分析')).toBeInTheDocument()
    expect(screen.getByText('volcengine/deepseek')).toBeInTheDocument()
    const host = container.querySelector('div[class*="block w-full"]')
    const shadow = host?.shadowRoot
    expect(shadow?.textContent).toContain('总体判定：不可验收')
    // 平台统一版式：注入 .ra-report 样式，隔离 AI 自带样式
    expect(shadow?.innerHTML).toContain('.ra-report')
    expect(shadow?.innerHTML).toContain('.ra-kpi')
  })

  it('片段契约：无外层 .ra-report 时自动补容器', () => {
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({
          ai_analysis: { status: 'completed', html: '<h2>关键指标</h2><p>接管率 99%</p>' },
        })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    expect(shadow?.querySelector('.ra-report')).not.toBeNull()
    expect(shadow?.textContent).toContain('接管率 99%')
  })

  it('完整文档输出仍兼容：只取 body 内容并去掉自带 <style>', () => {
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: HTML_DOC } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    expect(shadow?.textContent).toContain('总体判定：不可验收')
    // 模型自带的 body 背景色样式被剥离，不会覆盖平台版式
    expect(shadow?.innerHTML).not.toContain('background: #fff')
  })

  it('模型漏闭合卡片导致嵌套时，自动拍平为同级卡片', () => {
    const brokenHtml = `<div class="ra-report"><div class="ra-kpis">
      <div class="ra-kpi"><div class="ra-kpi-label">A</div>
        <div class="ra-kpi"><div class="ra-kpi-label">B</div></div>
      </div>
      <div class="ra-kpi"><div class="ra-kpi-label">C</div></div>
    </div></div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: brokenHtml } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    const grid = shadow?.querySelector('.ra-kpis')
    const cards = Array.from(shadow?.querySelectorAll('.ra-kpi') ?? [])
    expect(cards.length).toBe(3)
    expect(cards.every((card) => card.parentElement === grid)).toBe(true)
  })

  it('漏闭合把标题/图表解析进网格时，搬到网格后面并保持卡片同级', () => {
    const brokenHtml = `<div class="ra-report"><h2>关键指标</h2><div class="ra-kpis">
      <div class="ra-kpi"><div class="ra-kpi-label">A</div></div>
      <div class="ra-kpi"><div class="ra-kpi-label">B</div>
      <h2>分布与对比</h2>
      <table class="ra-chart" data-chart="bar" data-title="接管时延">
        <thead><tr><th>资源</th><th>ms</th></tr></thead>
        <tbody><tr><td>1-yibu</td><td>1755</td></tr></tbody>
      </table>
      <h2>风险与异常</h2>
    </div></div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: brokenHtml } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    const grid = shadow?.querySelector('.ra-kpis') as HTMLElement | null
    expect(grid?.querySelector('h2, table, figure')).toBeNull()
    const directCards = Array.from(grid?.children ?? []).filter((child) =>
      child.classList.contains('ra-kpi')
    )
    expect(directCards.length).toBe(2)
    // 标题与图表回到正文，统计图正常渲染
    expect(shadow?.querySelector('h2 + h2, h2')).not.toBeNull()
    expect(shadow?.querySelectorAll('.ra-bar-row').length).toBe(1)
    const headings = Array.from(shadow?.querySelectorAll('h2') ?? []).map(
      (node) => node.textContent
    )
    expect(headings).toContain('分布与对比')
  })

  it('统计图：data-chart 表格由平台渲染为条形图（不再显示原始表格）', () => {
    const chartHtml = `<div class="ra-report">
      <h2>分布与对比</h2>
      <table class="ra-chart" data-chart="bar" data-title="接管时延（按资源，ms）">
        <thead><tr><th>资源</th><th>接管时延(ms)</th></tr></thead>
        <tbody>
          <tr><td>1-yibu</td><td>1755 ms</td></tr>
          <tr><td>3-volcengine</td><td>2785 ms</td></tr>
        </tbody>
      </table>
    </div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: chartHtml } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    expect(shadow?.querySelectorAll('.ra-bar-row').length).toBe(2)
    expect(shadow?.querySelector('.ra-bar-fill')).not.toBeNull()
    expect(shadow?.querySelector('table')).toBeNull()
    expect(shadow?.textContent).toContain('接管时延（按资源，ms）')
    expect(shadow?.textContent).toContain('2785 ms')
  })

  it('连续多张统计图并排为网格（维度多时不逐张竖排）', () => {
    const charts = ['接管率（%）', '接管时延（ms）', '打断成功（%）']
      .map(
        (title, index) => `<table class="ra-chart" data-chart="bar" data-title="${title}">
        <thead><tr><th>资源</th><th>值</th></tr></thead>
        <tbody><tr><td>1-yibu</td><td>${index + 1}.5</td></tr></tbody>
      </table>`
      )
      .join('')
    const html = `<div class="ra-report"><h2>分布与对比</h2>${charts}<p>结论</p></div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    const groups = Array.from(shadow?.querySelectorAll('.ra-charts') ?? [])
    expect(groups.length).toBe(1)
    expect(groups[0]?.querySelectorAll('.ra-chart').length).toBe(3)
  })

  it('百分比图按 100% 取尺度：71.95% 的条长占 71.95%（单位来自标题）', () => {
    const chartHtml = `<div class="ra-report">
      <table class="ra-chart" data-chart="bar" data-title="接管率（%）">
        <thead><tr><th>资源</th><th>值</th></tr></thead>
        <tbody>
          <tr><td>1-yibu</td><td>71.95</td></tr>
          <tr><td>3-volcengine</td><td>3.51</td></tr>
        </tbody>
      </table>
    </div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: chartHtml } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    const fills = Array.from(shadow?.querySelectorAll<HTMLElement>('.ra-bar-fill') ?? [])
    expect(fills[0]?.style.width).toBe('71.95%')
    expect(fills[1]?.style.width).toBe('3.51%')
  })

  it('百分比图给比率（0.72）时换算为百分数，不按最大值归一', () => {
    const chartHtml = `<div class="ra-report">
      <table class="ra-chart" data-chart="bar" data-title="接管率占比（按资源，%）">
        <thead><tr><th>资源</th><th>接管率占比(%)</th></tr></thead>
        <tbody>
          <tr><td>1-yibu</td><td>0.72</td></tr>
          <tr><td>3-volcengine</td><td>0.04</td></tr>
        </tbody>
      </table>
    </div>`
    const { container } = render(
      <ReportAiAnalysis
        report={makeReport({ ai_analysis: { status: 'completed', html: chartHtml } })}
        onShowDetails={vi.fn()}
        onBack={vi.fn()}
        backLabel='返回'
      />
    )
    const shadow = container.querySelector('div[class*="block w-full"]')?.shadowRoot
    const fills = Array.from(shadow?.querySelectorAll<HTMLElement>('.ra-bar-fill') ?? [])
    expect(fills[0]?.style.width).toBe('72%')
    expect(fills[1]?.style.width).toBe('4%')
  })

  it('completed：点「查看详细数据」回调切回原报告', async () => {
    const { onShowDetails } = renderAnalysis(
      makeReport({ ai_analysis: { status: 'completed', html: HTML_DOC } })
    )
    await userEvent.click(screen.getByRole('button', { name: '查看详细数据' }))
    expect(onShowDetails).toHaveBeenCalledTimes(1)
  })

  it('running：显示生成中并提供切回详细数据', () => {
    renderAnalysis(makeReport({ ai_analysis: { status: 'running' } }))
    expect(screen.getByText('灵犀分析生成中…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '查看详细数据' })).toBeInTheDocument()
  })

  it('failed：显示失败原因，报告数据不受影响', () => {
    renderAnalysis(
      makeReport({
        ai_analysis: { status: 'failed', error: '模型未返回 HTML 文档' },
      })
    )
    expect(screen.getByText('灵犀分析生成失败')).toBeInTheDocument()
    expect(screen.getByText('模型未返回 HTML 文档')).toBeInTheDocument()
  })
})
