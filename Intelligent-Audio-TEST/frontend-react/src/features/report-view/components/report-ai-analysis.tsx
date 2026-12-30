/**
 * 报告灵犀分析视图（报告页优先展示）。
 *
 * 报告生成时勾选「生成灵犀分析」后，报告详情 `ai_analysis` 携带一份 HTML 分析报告：
 * 本组件把它作为报告页首屏（running 显示生成中、failed 显示失败原因），
 * 并提供「查看详细数据」切回原报告正文。
 *
 * 版式策略：模型只输出语义片段（`.ra-report` + 约定 class），样式由
 * REPORT_AI_ANALYSIS_CSS 统一注入 Shadow DOM——每份报告观感一致、跟随主题，
 * 且 AI 内容不会污染平台样式（也不受平台样式干扰）。
 */
import DOMPurify from 'dompurify'
import { Sparkles } from 'lucide-react'
import { useEffect, useMemo, useRef } from 'react'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import type { ReportDetailData } from '@/domain/models/report'

import { REPORT_AI_ANALYSIS_CSS } from './report-ai-analysis-styles'

/** 净化后的分析片段：保留语义标签，去掉脚本/样式与外链资源。 */
function prepareFragment(html: string): string {
  const sanitized = DOMPurify.sanitize(
    html.replace(/<style[\s\S]*?<\/style>/gi, ''),
    {
      FORBID_TAGS: ['script', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form'],
      FORBID_ATTR: ['srcdoc', 'onerror', 'onload', 'onclick'],
      ADD_ATTR: ['class', 'style', 'colspan', 'rowspan', 'data-chart', 'data-title'],
    }
  )
  const bodyMatch = sanitized.match(/<body[^>]*>([\s\S]*?)<\/body>/i)
  const fragment = (bodyMatch ? bodyMatch[1] : sanitized).trim()
  // 模型未按契约输出外层容器时补一层，保证平台样式生效
  if (/class=(["'])[^"']*\bra-report\b/.test(fragment)) return fragment
  return `<div class="ra-report">${fragment}</div>`
}

/** 数值解析：容忍「1,711 ms」「99.7%」等展示格式 */
function parseChartValue(text: string): number | null {
  const cleaned = text.replace(/[^0-9.+-]/g, '')
  if (!cleaned) return null
  const value = Number(cleaned)
  return Number.isFinite(value) ? value : null
}

/**
 * 把 `<table class="ra-chart" data-chart="bar">` 渲染成条形图。
 * 模型只负责给「标签 + 数值」表格（可靠），绘图与配色由平台统一负责。
 */
function enhanceCharts(root: ShadowRoot) {
  root.querySelectorAll<HTMLTableElement>('table[data-chart="bar"]').forEach((table) => {
    const items = Array.from(table.querySelectorAll('tbody tr'))
      .map((row) => {
        const cells = Array.from(row.children)
        const label = (cells[0]?.textContent ?? '').trim()
        const raw = (cells[1]?.textContent ?? '').trim()
        return { label, raw, value: parseChartValue(raw) }
      })
      .filter((item): item is { label: string; raw: string; value: number } =>
        !!item.label && item.value !== null
      )
    if (items.length === 0) return

    // 百分比图按 100% 取尺度（71.95% 应占 72% 而不是接近满条），其余按本图最大值相对比较。
    // 单元格常只写数字（71.95），百分比单位来自标题/表头，因此两处都要看。
    const values = items.map((item) => Math.abs(item.value))
    const maxValue = Math.max(...values, 1)
    const unitText = `${table.getAttribute('data-title') ?? ''}${
      table.querySelector('thead th:nth-child(2)')?.textContent ?? ''
    }`
    const isPercent =
      unitText.includes('%') || items.every((item) => item.raw.includes('%'))
    // 少数报告直接给比率（0.72），百分比图上要换算回百分数
    const isRatio = isPercent && maxValue <= 1
    const toWidth = (value: number) => {
      const magnitude = Math.abs(value)
      let percent = (magnitude / maxValue) * 100
      if (isPercent) percent = isRatio ? magnitude * 100 : magnitude
      return Number(Math.min(100, Math.max(2, percent)).toFixed(2))
    }
    const chart = document.createElement('div')
    chart.className = 'ra-chart'
    const title = table.getAttribute('data-title')
    if (title) {
      const heading = document.createElement('p')
      heading.className = 'ra-chart-title'
      heading.textContent = title
      chart.appendChild(heading)
    }
    for (const item of items) {
      const row = document.createElement('div')
      row.className = 'ra-bar-row'
      const label = document.createElement('span')
      label.className = 'ra-bar-label'
      label.textContent = item.label
      const track = document.createElement('span')
      track.className = 'ra-bar-track'
      const fill = document.createElement('span')
      fill.className = 'ra-bar-fill'
      fill.style.width = `${toWidth(item.value)}%`
      track.appendChild(fill)
      const value = document.createElement('span')
      value.className = 'ra-bar-value'
      value.textContent = item.raw
      row.append(label, track, value)
      chart.appendChild(row)
    }
    table.replaceWith(chart)
  })
}

/** 连续多张统计图并排成网格（维度多时 4~6 张图竖排过长） */
function groupCharts(root: ShadowRoot) {
  const charts = Array.from(root.querySelectorAll<HTMLElement>('.ra-chart'))
  // 先记录原始相邻关系：节点移入网格后 nextElementSibling 已不再是文档顺序
  const nextSibling = new Map<Element, Element | null>()
  for (const chart of charts) nextSibling.set(chart, chart.nextElementSibling)

  let group: HTMLElement | null = null
  let prev: HTMLElement | null = null
  for (const chart of charts) {
    if (group && prev && nextSibling.get(prev) === chart) {
      group.appendChild(chart)
    } else {
      group = document.createElement('div')
      group.className = 'ra-charts'
      chart.before(group)
      group.appendChild(chart)
    }
    prev = chart
  }
}

/** 模型漏闭合 `</div>` 时，后续标题/图表会被解析进卡片网格：提升出来并按文档顺序复原 */
const HOIST_SELECTOR = 'h1, h2, h3, table, figure, section, ul, ol, p, .ra-callout'

function normalizeKpiGrids(root: ShadowRoot) {
  root.querySelectorAll<HTMLElement>('.ra-kpis').forEach((grid) => {
    const cards = Array.from(grid.querySelectorAll<HTMLElement>('.ra-kpi'))
    if (cards.length === 0) return

    // 1) 把误入网格的分区级内容（标题/图表/列表/段落）搬到网格后面（保持文档顺序）
    let anchor: Element = grid
    for (const node of Array.from(grid.querySelectorAll<HTMLElement>(HOIST_SELECTOR))) {
      anchor.after(node)
      anchor = node
    }

    // 2) 卡片按文档顺序重建为网格同级（修掉卡片套卡片）
    for (const card of cards) grid.appendChild(card)
  })
}

function ShadowAnalysis({ html }: { html: string }) {
  const hostRef = useRef<HTMLDivElement>(null)
  const fragment = useMemo(() => prepareFragment(html), [html])

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const root = host.shadowRoot ?? host.attachShadow({ mode: 'open' })
    root.innerHTML = `<style>${REPORT_AI_ANALYSIS_CSS}</style>${fragment}`
    normalizeKpiGrids(root)
    enhanceCharts(root)
    groupCharts(root)

    const syncDark = () => {
      root.host.classList.toggle('dark', document.documentElement.classList.contains('dark'))
    }
    syncDark()
    const observer = new MutationObserver(syncDark)
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [fragment])

  return <div ref={hostRef} className='block w-full' />
}

export function ReportAiAnalysis(props: {
  report: ReportDetailData
  /** 「查看详细数据」：切回原报告正文 */
  onShowDetails: () => void
  /** 返回来源页 */
  onBack: () => void
  backLabel: string
}) {
  const analysis = props.report.ai_analysis
  const status = analysis?.status ?? 'none'

  return (
    <main id='content' className='mx-auto w-full max-w-[1200px] px-4 py-6 sm:px-6'>
      <div className='bg-card flex flex-wrap items-center gap-2 rounded-xl border px-4 py-3'>
        <Button variant='outline' size='sm' onClick={props.onBack}>
          {props.backLabel}
        </Button>
        <span className='flex min-w-0 items-center gap-1.5 text-sm font-semibold'>
          <Sparkles aria-hidden='true' className='text-primary size-4 shrink-0' />
          灵犀分析
        </span>
        <span className='min-w-0 truncate text-sm'>{props.report.name}</span>
        {analysis?.model && (
          <span className='text-muted-foreground hidden font-mono text-xs sm:inline'>
            {analysis.model}
          </span>
        )}
        <span className='ms-auto'>
          <Button size='sm' variant='secondary' onClick={props.onShowDetails}>
            查看详细数据
          </Button>
        </span>
      </div>

      {status === 'running' && (
        <div className='bg-card mt-4 space-y-3 rounded-xl border p-5' aria-busy='true'>
          <p className='flex items-center gap-2 text-sm font-medium'>
            <Sparkles aria-hidden='true' className='text-primary size-4 animate-pulse' />
            灵犀分析生成中…
          </p>
          <p className='text-muted-foreground text-xs'>
            由报告创建人的模型供应商生成，通常需要数十秒；生成完成后本页自动刷新。
            也可以先查看详细数据。
          </p>
          <Skeleton className='h-24 w-full rounded-lg' />
          <Skeleton className='h-24 w-full rounded-lg' />
        </div>
      )}

      {status === 'failed' && (
        <div className='bg-card mt-4 space-y-2 rounded-xl border p-5'>
          <p className='text-destructive text-sm font-medium'>灵犀分析生成失败</p>
          <p className='text-muted-foreground text-xs'>
            {analysis?.error || '模型未返回有效结果，报告数据本身不受影响。'}
          </p>
          <Button size='sm' variant='outline' onClick={props.onShowDetails}>
            查看详细数据
          </Button>
        </div>
      )}

      {status === 'completed' && analysis?.html && (
        <div className='bg-card mt-4 overflow-hidden rounded-xl border'>
          <ShadowAnalysis html={analysis.html} />
        </div>
      )}
    </main>
  )
}
