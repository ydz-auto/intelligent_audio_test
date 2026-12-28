/**
 * 用例详情弹窗（§5.2；interfaces/features/test-execution/modals；Dialog sm:max-w-4xl，
 * 内滚 contentHeight='min(72dvh,720px)'）。
 * 头：用例名 + 双状态徽章 + 耗时 + 评分徽章 + CaseIdBadge（点击复制）+ 设备名列表。
 * 分节①执行结果与指标——轮次 Tab（第1轮…第N轮 / 整体，单轮不渲染 Tab 栏）+ 指标×设备表
 * （行=指标、列=设备，V9.7.10 currentRoundTableData 同口径）+ ASR/翻译参考文本块 +
 * 结果音频（`result_audios`，按设备分组、**不随轮次 Tab 过滤**，10 §5.2 ① INT-1723 ⑤）+
 * 执行结果音频字段（`algorithm_results` 的 audio_file 项，按当前 Tab 轮次过滤，V9.7.10 结果字段口径）；
 * 试听→INT-356 弹窗复用；换用例时轮次 Tab 复位到第一个有数据的 Tab。
 * 分节②执行日志——等宽容器 + 分页 100 条/页，展示序旧→新，向上滚动触顶自动加载更早日志（累积分页，按用例重置）。
 * 数据源 GET /tasks/{taskId}/cases/{caseId}/detail + /results + GET /logs?task_id&test_case_id。
 * 复核入口（INT-1055/INT-1066，10 §5.2 注记 3）：分节①区头右侧「人工复核」/「AI 复核」两钮
 * （终态任务 + fetchCaseResults 有执行结果时显；无执行结果不开放）——人工复核 → 19 §3.2 弹窗
 * （task.result.review）；AI 复核 → 19 §5 灵犀Agent 复核会话（task.result.ai_review，可追问）。
 * 接线：任务详情路由页（09 §4.4 onCaseSelect）与测试执行步骤四共用本组件。
 */
import { Clipboard, ClipboardCheck, Download, ListChecks, Play, ScrollText, Sparkles } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'

import type { CaseResultForReview } from '@/domain/models/review'
import {
  caseEvaluationStatusLabel,
  caseEvaluationStatusTone,
  executionStatusLabel,
  toAiReviewDimensionIds,
} from '@/domain/models/review'
import type {
  CaseAlgorithmResult,
  CaseAudioResult,
  CaseResultAudioField,
  CaseRoundTab,
} from '@/domain/models/testExecution'
import { stream, streamByPath } from '@/infrastructure/api/audios-api'
import { fetchCaseExecutionDetail, fetchCaseLogs } from '@/infrastructure/api/test-execution-api'
import { fetchTaskDetail } from '@/infrastructure/api/tasks-list-api'
import { usePermissions } from '@/application/hooks/use-permissions'
import { AiButton } from '@/components/common/ai-button'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { CaseAnalysisSection } from '@/features/ai-analysis/components/case-analysis-section'
import { StatusBadge } from '@/features/dashboard/components/ui/status-badge'
import {
  AudioPlayerModal,
  type AudioItemMeta,
} from '@/features/report-view/components/case-report-detail/audio-player-modal'
import { formatResultValue } from '@/features/report-view/components/case-report-detail/case-report-utils'
import { TargetTabBar } from '@/features/report-view/components/case-report-detail/target-tab-bar'
import { useCaseLogDownload } from '@/features/report-view/components/modals/use-case-log-download'
import { AiReviewSessionDialog } from '@/features/ai-review/ai-review-session-dialog'
import { ManualReviewDialog } from '@/features/tasks/components/manual-review-dialog'
import {
  ALL_TARGETS,
  CaseDetailExecutionResults,
  RoundTabBar,
} from './case-detail-results'
import { copyText } from '@/lib/clipboard'
import { cn } from '@/lib/utils'

interface CaseDetailDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  taskId: number
  caseId: string
}

/** 执行日志条目（GET /logs items；分页累积展示） */
type CaseLogEntry = {
  id: number
  timestamp: string
  level: 'info' | 'warn' | 'error'
  message: string
}

/**
 * 执行结果音频字段（algorithm_results 的 audio_file 项）按当前 Tab 过滤——
 * V9.7.10 `currentRoundResultTextFields`（TestCaseReportDetail.vue:834-891）同口径：
 * - 单轮「指标」Tab / 无 Tab：全部；
 * - 「整体」Tab：无维度归属（设备/API 执行结果）全部显示，有维度归属只显示 `@overall` 项；
 * - 轮次 Tab：无轮次标记的字段所有 Tab 都显示，有轮次标记的只在本轮（`@overall` 不混入）。
 */
function isAudioFieldVisible(
  field: CaseResultAudioField,
  tab: CaseRoundTab | null
): boolean {
  if (!tab || tab.kind === 'all') return true
  if (tab.kind === 'overall') {
    return field.dimensionName == null ? true : field.overall
  }
  if (field.overall) return false
  if (field.round == null) return true
  return field.round === tab.round
}

/** Tab 是否有评估数据（V9.7.10 tabHasMetricData：有非空值才算） */
function tabHasData(tab: CaseRoundTab): boolean {
  return tab.rows.some((row) =>
    Object.values(row.values).some((value) => value !== '' && value !== '—')
  )
}

/** 结果类型展示名（与 testCaseAdapter 列名后缀同口径） */
const RESULT_TYPE_TEXT: Record<string, string> = {
  realtime: '实时',
  final: '最终',
  recording: '录音',
  default: '默认',
}

/** 设备列名去掉「（实时/最终/录音/默认）」后缀，还原结果行使用的基础设备名 */
function stripResultTypeSuffix(label: string, type?: string | null): string {
  if (!type) return label
  const text = RESULT_TYPE_TEXT[type] ?? type
  const suffix = `（${text}）`
  return label.endsWith(suffix) ? label.slice(0, -suffix.length) : label
}

/**
 * 分节① API/voice_llm 用例结果摘要（INT-1066 返工，10 §5.2 同口径对齐旧 Vue TestCaseDetailModal）：
 * devices 空但 /results 或 /detail.algorithm_results 有结果时展示真实结果，与「人工复核」可用态一致，
 * 不再直接判「暂无执行结果」。两数据源并存时依次展示「执行结果行」（/results）与「算法结果指标」
 * （algorithm_results 扁平项，值经 report 域 formatResultValue 格式化）。
 */
function ApiCaseResultSummary({
  results,
  algorithmResults,
}: {
  results: CaseResultForReview[]
  algorithmResults: CaseAlgorithmResult[]
}) {
  const hasResults = results.length > 0
  const hasAlgorithm = (algorithmResults ?? []).length > 0
  if (!hasResults && !hasAlgorithm) {
    return <p className='text-muted-foreground py-6 text-center text-sm'>暂无执行结果</p>
  }
  return (
    <div className='space-y-3'>
      {hasResults && (
        <div className='overflow-hidden rounded-lg border'>
          <table className='w-full text-left text-sm'>
            <thead className='bg-muted/50 border-b'>
              <tr className='text-muted-foreground text-xs'>
                <th className='px-3 py-2 font-medium'>资源</th>
                <th className='px-3 py-2 font-medium'>结果</th>
                <th className='px-3 py-2 text-end font-medium'>响应</th>
              </tr>
            </thead>
            <tbody>
              {results.map((r) => (
                <tr key={r.id} className='border-b last:border-0 hover:bg-muted/30'>
                  <td className='px-3 py-2'>
                    <span className='font-medium'>
                      {r.deviceName ?? r.apiName ?? `结果 ${r.id}`}
                    </span>
                    {r.errorMessage && (
                      <span className='text-destructive ml-1 text-xs'>{r.errorMessage}</span>
                    )}
                  </td>
                  <td className='px-3 py-2'>
                    <StatusBadge
                      label={r.executionStatus === 'completed' ? '执行完成' : r.executionStatus ?? '—'}
                      variant={
                        r.executionStatus === 'completed'
                          ? 'success'
                          : r.executionStatus === 'failed'
                            ? 'danger'
                            : 'warning'
                      }
                    />
                  </td>
                  <td className='px-3 py-2 text-end font-mono text-xs tabular-nums'>
                    {r.responseTime != null ? `${r.responseTime}ms` : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {hasAlgorithm && (
        <div className='overflow-hidden rounded-lg border'>
          <table className='w-full text-left text-sm'>
            <thead className='bg-muted/50 border-b'>
              <tr className='text-muted-foreground text-xs'>
                <th className='px-3 py-2 font-medium'>算法结果指标</th>
                <th className='px-3 py-2 font-medium'>值</th>
              </tr>
            </thead>
            <tbody>
              {(algorithmResults ?? []).map((row, index) => (
                <tr
                  key={row.paramCode ?? index}
                  className='border-b align-top last:border-0 hover:bg-muted/30'
                >
                  <td className='px-3 py-2 font-medium'>{row.label ?? row.paramCode}</td>
                  <td className='px-3 py-2 break-all font-mono text-xs whitespace-pre-wrap tabular-nums'>
                    {formatResultValue(row.value, row.paramType)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

export function CaseDetailDialog({ open, onOpenChange, taskId, caseId }: CaseDetailDialogProps) {
  // 日志分页视图：按用例 key 绑定，向上滚动触顶累积加载更早日志（换用例自动重置到第 1 页）
  // 展示序为旧→新（后端返回新→老，每页反转后 prepend 到头部），最新日志在底部
  const logsKey = `${taskId}:${caseId}`
  const [logView, setLogView] = useState<{ key: string; page: number; items: CaseLogEntry[] }>({
    key: '',
    page: 1,
    items: [],
  })
  const logPage = logView.key === logsKey ? logView.page : 1
  const logEntries = logView.key === logsKey ? logView.items : []
  /** 触顶翻页并发闸（logsQuery.isFetching 下一帧才生效） */
  const logLoadingRef = useRef(false)
  const logScrollRef = useRef<HTMLDivElement>(null)
  const logSectionRef = useRef<HTMLElement>(null)
  /**
   * 日志区进入视口后才拉日志：大任务 /logs 首轮需要逐行扫描数百 MB 日志文件（可达数秒），
   * 弹窗一打开就请求会明显拖慢用例详情；改为滚动到日志区再按需加载。
   */
  const [logSectionVisible, setLogSectionVisible] = useState(false)
  /** 加载更早页前的滚动快照，prepend 后按高度差补偿保持视口 */
  const logPrependRef = useRef<{ top: number; height: number } | null>(null)
  // 轮次 Tab 选中态绑定 caseId：换用例即失配 → 复位到第一个有数据的 Tab（P3，V9.7.10 :1317-1328）
  const [tabChoice, setTabChoice] = useState<{ caseId: string; tabKey: string } | null>(null)
  /** 目标（被测设备/API）切换：ALL_TARGETS = 全部对比（现状）；其余只作用该目标 */
  const [targetChoice, setTargetChoice] = useState<{ caseId: string; target: string } | null>(null)
  // 同用例关闭重开也要复位（INT-1861）：弹窗由父层常驻挂载，React 不会重挂，
  // V9.7.10 的详情组件则随每次打开重新初始化（V9.7.10 :1317-1328）。
  // 只在「打开」边沿清空：关闭动画期间不闪回第一枚 Tab。
  const wasOpenRef = useRef(open)
  useLayoutEffect(() => {
    if (open && !wasOpenRef.current) setTabChoice(null)
    wasOpenRef.current = open
  }, [open])
  const [playingAudio, setPlayingAudio] = useState<AudioItemMeta | null>(null)
  const [manualReviewOpen, setManualReviewOpen] = useState(false)
  const [aiReviewOpen, setAiReviewOpen] = useState(false)
  const { hasPermission } = usePermissions()
  // 下载日志两段流程（文件选择 → 进度 Dialog，与报告具体用例一致）
  const logDownload = useCaseLogDownload({ taskId })

  const detailQuery = useQuery({
    queryKey: ['test-execution', 'case-detail', taskId, caseId],
    queryFn: () => fetchCaseExecutionDetail(taskId, caseId),
    enabled: open,
    staleTime: 30_000,
  })
  const logsQuery = useQuery({
    queryKey: ['test-execution', 'case-logs', taskId, caseId, logPage],
    queryFn: () => fetchCaseLogs(taskId, caseId, logPage),
    enabled: open && logSectionVisible,
    staleTime: 15_000,
  })
  useEffect(() => {
    if (!open) {
      setLogSectionVisible(false)
      return
    }
    const el = logSectionRef.current
    if (logSectionVisible || !el) return
    // 不支持 IntersectionObserver 的环境（如测试）退回立即加载
    if (typeof IntersectionObserver === 'undefined') {
      setLogSectionVisible(true)
      return
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setLogSectionVisible(true)
      },
      { rootMargin: '200px' }
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [open, logSectionVisible, detailQuery.data])
  // 日志分页到达：每页反转成旧→新后 prepend（更早的页在上方），按 id 去重；
  // 换用例先清空基线。首屏/换用例滚到底部展示最新，prepend 时补偿高度保持视口。
  useEffect(() => {
    const data = logsQuery.data
    if (!data) return
    const prepend = logPrependRef.current
    setLogView((prev) => {
      const base = prev.key === logsKey ? prev.items : []
      const seen = new Set(base.map((item) => item.id))
      const older = data.items.filter((item) => !seen.has(item.id)).reverse()
      return {
        key: logsKey,
        page: data.page,
        items: older.length === 0 ? base : [...older, ...base],
      }
    })
    if (prepend) {
      logPrependRef.current = null
      requestAnimationFrame(() => {
        const el = logScrollRef.current
        if (el) el.scrollTop = prepend.top + (el.scrollHeight - prepend.height)
      })
    } else if (data.page === 1) {
      requestAnimationFrame(() => {
        const el = logScrollRef.current
        if (el) el.scrollTop = el.scrollHeight
      })
    }
  }, [logsQuery.data, logsKey])
  // 请求落定（成功或失败）即释放并发闸
  useEffect(() => {
    if (!logsQuery.isFetching) logLoadingRef.current = false
  }, [logsQuery.isFetching])

  /** 触顶加载更早日志（并发闸 + 已加载齐 total 即止；page+1=更老） */
  const loadMoreLogs = () => {
    if (logLoadingRef.current) return
    const total = logsQuery.data?.total ?? 0
    if (logEntries.length >= total) return
    const el = logScrollRef.current
    logPrependRef.current = el ? { top: el.scrollTop, height: el.scrollHeight } : null
    logLoadingRef.current = true
    setLogView((prev) => {
      const base = prev.key === logsKey ? prev : { key: logsKey, page: 1, items: [] }
      return { ...base, page: base.page + 1 }
    })
  }
  // INT-1064 复核入口准入（10 §5.2：终态任务 + 有执行结果 + task.result.ai_review）
  const taskQuery = useQuery({
    queryKey: ['tasks', 'detail', taskId],
    queryFn: () => fetchTaskDetail(taskId),
    enabled: open && taskId > 0,
    staleTime: 30_000,
  })

  const detail = detailQuery.data
  const targetNames = (detail?.devices ?? []).map((d) => d.deviceName)
  const activeTarget =
    targetChoice && targetChoice.caseId === caseId ? targetChoice.target : ALL_TARGETS
  /**
   * 目标切换后的作用域：评分指标表列 / 执行结果行 / 参考文本 / 结果音频一起收窄；
   * 选「全部对比」时保持原对象（现状不变）。
   * 同名设备多结果类型时列名为「设备（实时/最终/录音）」，结果行仍按基础设备名 +
   * result_type 下发，这里拆回基础名并按类型二次过滤，避免收窄后混入其他类型结果。
   */
  const scopedDetail = (() => {
    if (!detail || activeTarget === ALL_TARGETS) return detail
    const activeDevice = detail.devices.find((d) => d.deviceName === activeTarget)
    const activeType = activeDevice?.resultType ?? null
    const baseName = activeDevice
      ? stripResultTypeSuffix(activeDevice.deviceName, activeType)
      : activeTarget
    const matchName = (name: string | null | undefined) => (name ?? '') === baseName
    const matchType = (type: string | null | undefined) =>
      activeType == null || (type ?? 'default') === activeType
    return {
      ...detail,
      devices: detail.devices.filter((d) => d.deviceName === activeTarget),
      results: detail.results.filter(
        (r) => matchType(r.resultType) && (matchName(r.deviceName) || matchName(r.apiName))
      ),
      resultAudios: detail.resultAudios.filter((a) => matchName(a.deviceName || '未标注设备')),
      resultAudioFields: detail.resultAudioFields.filter((f) => matchName(f.deviceName)),
    }
  })()
  // INT-1688：执行结果行随详情一并取回（/results），不再单独查询
  const caseResults: CaseResultForReview[] = detail?.results ?? []
  /** 目标切换后的结果行（全部对比时与 caseResults 相同） */
  const scopedCaseResults: CaseResultForReview[] = scopedDetail?.results ?? []
  const taskTerminal = ['completed', 'failed', 'stopped', 'skipped'].includes(
    taskQuery.data?.status ?? ''
  )
  const hasCaseResults = caseResults.length > 0
  // INT-1279 P2：dimension_ids 源（taskQuery.data.cases）异步加载——与 canAiReview 同 gate
  // 在 taskQuery.data 就绪后再计算；taskLoading 期间入口不可见，避免维度静默缺省 → 真实库 400。
  const aiReviewReady = taskQuery.data != null && !taskQuery.isLoading
  // INT-1279：用例评估维度 id（任务用例简报 evaluation_dimensions 溯源；真实库结果无 LLM 判分维度时显式传）
  const aiReviewDimensionIds = toAiReviewDimensionIds(
    taskQuery.data?.cases?.find((c) => c.caseId === caseId)?.evaluationDimensions
  )
  // 复核按钮位置以 10 §5.2「分节①区头右侧」收口（注记 3）：终态任务 + 有执行结果 + 权限
  // 人工复核（task.result.review）→ 19 §3.2 弹窗；AI 复核（task.result.ai_review）→ 19 §5 会话
  const canManualReview =
    taskTerminal && hasCaseResults && hasPermission('task.result.review')
  const canAiReview =
    aiReviewReady &&
    taskTerminal &&
    hasCaseResults &&
    hasPermission('task.result.ai_review')

  /** INT-1279 P2：AI 复核发起前等任务详情查询解析（防御性 gate——canAiReview 已要求 taskQuery.data
   *  就绪，此等待兜底极端时序，确保 dimension_ids 可用后再打开会话） */
  const openAiReview = async () => {
    if (taskQuery.isLoading) {
      await taskQuery.refetch()
    }
    setAiReviewOpen(true)
  }

  const copyCaseId = async () => {
    const ok = await copyText(caseId)
    toast[ok ? 'success' : 'error'](ok ? '已复制' : '复制失败，请手动复制')
  }

  /** 结果/参考音频试听：直出 url → 音频库 id → 静态路径换预签名地址，三种来源统一到 INT-356 弹窗 */
  const playAudio = async (
    audio: {
      url: string | null
      path?: string | null
      audioId?: number | null
      audioName?: string | null
    },
    audioType: 'result' | 'reference'
  ) => {
    try {
      const url =
        audio.url ??
        (audio.audioId != null
          ? await stream(audio.audioId)
          : audio.path
            ? await streamByPath(audio.path)
            : null)
      if (!url) throw new Error('音频地址缺失')
      setPlayingAudio({
        audio_id: audio.audioId ?? audio.audioName ?? '',
        audio_name: audio.audioName ?? undefined,
        audio_type: audioType,
        url,
      })
    } catch {
      toast.error('音频播放地址获取失败')
    }
  }

  const roundTabs = detail?.roundTabs ?? []
  /** 第一个有评估数据的 Tab（V9.7.10 tabHasMetricData + :1317-1328 初始化口径） */
  const firstTabWithDataKey =
    (roundTabs.find(tabHasData) ?? roundTabs[0])?.key ?? null
  /** 换用例或所选 Tab 消失 → 回第一个有数据的 Tab（不再只做越界钳制，P3） */
  const activeTabKey =
    tabChoice &&
    tabChoice.caseId === caseId &&
    roundTabs.some((tab) => tab.key === tabChoice.tabKey)
      ? tabChoice.tabKey
      : firstTabWithDataKey
  const currentTab = roundTabs.find((tab) => tab.key === activeTabKey) ?? null

  /** 执行结果块（report 域组件）轮次 Tab 选择：label → 弹窗 tabChoice（与顶部 Tab 条同轴） */
  const handleRoundLabelSelect = (label: string) => {
    const tab = roundTabs.find((t) => t.label === label)
    if (tab) setTabChoice({ caseId, tabKey: tab.key })
  }

  /**
   * 参考音频（audio_list，带 roundNumber）按当前 Tab 轮次过滤（现状保留，10 §5.2 本次返工未改口径）：
   * 「整体」Tab 与单轮「指标」Tab 展示全部；轮次 Tab 只留本轮与无轮次信息的音频。
   */
  const audiosForCurrentTab = (audios: CaseAudioResult[]) => {
    if (!currentTab || currentTab.kind !== 'round') return audios
    return audios.filter((audio) => audio.round == null || audio.round === currentTab.round)
  }
  const currentReferenceAudios = detail ? audiosForCurrentTab(detail.referenceAudios) : []

  /** 结果音频（result_audios）不随轮次 Tab 过滤（10 §5.2 ① INT-1723 ⑤）：按设备分组全量展示。
   *  随目标切换收窄（选中 API/设备后只留该目标）。 */
  const resultAudioGroups = (() => {
    const groups: Array<{ deviceName: string; audios: CaseAudioResult[] }> = []
    for (const audio of scopedDetail?.resultAudios ?? []) {
      const deviceName = audio.deviceName || '未标注设备'
      const group = groups.find((g) => g.deviceName === deviceName)
      if (group) group.audios.push(audio)
      else groups.push({ deviceName, audios: [audio] })
    }
    return groups
  })()

  /** 执行结果音频字段（algorithm_results 的 audio_file 项）按当前 Tab + 目标过滤 */
  const visibleResultAudioFields = (scopedDetail?.resultAudioFields ?? []).filter((field) =>
    isAudioFieldVisible(field, currentTab)
  )

  /** 有目标（设备/API）即渲染指标×目标表：targets 全量含未执行目标，
   *  未执行时指标值为「—」，不再因无结果行退回结果摘要（目标必须可见）。 */
  const hasDeviceTable = (detail?.devices.length ?? 0) > 0
  /**
   * 有任意执行数据 → 渲染 V9.7.10 全块（评分指标/多轮对话/执行结果——参考数据、用例参数、
   * 评估结果、设备·API 执行结果、时间轴对比、音频时间轴）。API/voice_llm 用例（devices 空）
   * 有 algorithm_results/results/reference_params 时同样走全块（V9.7.10 hasAnyResultData 口径），
   * 仅评分指标表在无设备列时隐藏；真无数据才回退结果摘要空态。
   */
  const hasExecutionData =
    detail != null &&
    (hasDeviceTable ||
      caseResults.length > 0 ||
      (detail.algorithmResults?.length ?? 0) > 0 ||
      detail.referenceAudios.length > 0 ||
      detail.resultAudios.length > 0 ||
      Object.keys(detail.referenceParams ?? {}).length > 0)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-4xl' data-slot='case-detail-dialog'>
        <DialogHeader className='text-start'>
          {detail ? (
            <div className='flex items-start justify-between gap-2'>
              <div className='min-w-0 space-y-2'>
                <div className='flex flex-wrap items-center gap-2'>
                  <DialogTitle className='text-lg font-semibold'>{detail.name}</DialogTitle>
                  <button
                    type='button'
                    onClick={copyCaseId}
                    className='bg-muted text-muted-foreground hover:bg-accent inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-mono text-xs'
                    title='点击复制用例 ID'
                  >
                    {caseId}
                    <Clipboard aria-hidden='true' className='size-3' />
                  </button>
                </div>
                <div className='flex flex-wrap items-center gap-2'>
                  <StatusBadge
                    label={
                      detail.executionStatus === 'completed'
                        ? '执行完成'
                        : executionStatusLabel(detail.executionStatus)
                    }
                    variant={
                      detail.executionStatus === 'completed'
                        ? 'success'
                        : detail.executionStatus === 'failed'
                          ? 'danger'
                          : 'warning'
                    }
                  />
                  <StatusBadge
                    label={caseEvaluationStatusLabel(
                      detail.executionStatus,
                      detail.evaluationStatus
                    )}
                    variant={caseEvaluationStatusTone(
                      detail.executionStatus,
                      detail.evaluationStatus
                    )}
                  />
                  {detail.duration != null && (
                    <span className='text-muted-foreground text-sm'>耗时 {detail.duration}s</span>
                  )}
                  {detail.score != null && (
                    <StatusBadge
                      label={`评分 ${detail.score}`}
                      variant={detail.score >= 80 ? 'success' : 'warning'}
                    />
                  )}
                  <span className='flex flex-wrap gap-1'>
                    {detail.devices.map((d) => (
                      <Badge key={d.deviceName} variant='outline' className='text-[11px]'>
                        {d.deviceName}
                      </Badge>
                    ))}
                  </span>
                </div>
              </div>
              <Button
                variant='outline'
                size='sm'
                className='h-7 shrink-0 gap-1 px-2 text-xs'
                onClick={() => logDownload.openLogFileSelect({ id: caseId, name: detail.name })}
              >
                <Download aria-hidden='true' className='size-3.5' />
                下载日志
              </Button>
            </div>
          ) : (
            <DialogTitle>用例详情</DialogTitle>
          )}
        </DialogHeader>

        {detailQuery.isLoading ? (
          <div aria-busy='true' className='space-y-3 py-2'>
            <Skeleton className='h-40 w-full rounded-lg' />
            <Skeleton className='h-52 w-full rounded-lg' />
          </div>
        ) : detailQuery.isError || !detail ? (
          <Alert variant='destructive'>
            <AlertDescription className='text-sm'>
              加载失败，请重试
            </AlertDescription>
          </Alert>
        ) : (
          <div className='max-h-[min(72dvh,720px)] space-y-6 overflow-y-auto pr-1'>
            {/* 执行失败原因：派发阶段失败（gRPC 不可达/设备占用等）没有执行结果与日志，
                原因只能取 detail.error_message，否则只能看到空的执行日志 */}
            {detail.executionStatus === 'failed' && detail.errorMessage && (
              <Alert variant='destructive'>
                <AlertDescription className='text-sm'>
                  失败原因：{detail.errorMessage}
                </AlertDescription>
              </Alert>
            )}
            {/* ①执行结果与指标（区头右侧 = 复核入口，10 §5.2 注记 3） */}
            <CaseAnalysisSection taskId={taskId} caseId={caseId} />
            <section>
              <div className='mb-2 flex items-center justify-between gap-2'>
                <h4 className='flex items-center gap-1.5 text-sm font-semibold'>
                  <ListChecks aria-hidden='true' className='text-muted-foreground size-4' />
                  执行结果与指标
                </h4>
                {canManualReview && (
                  <Button
                    variant='ghost'
                    size='sm'
                    className='text-muted-foreground h-7 gap-1 text-xs'
                    onClick={() => setManualReviewOpen(true)}
                    title='人工复核（改判执行/评估状态 + 备注必填留痕）'
                  >
                    <ClipboardCheck aria-hidden='true' className='size-3' />
                    人工复核
                  </Button>
                )}
                {canAiReview && (
                  <AiButton
                    size='sm'
                    className='text-foreground h-7 gap-1 px-2 text-xs'
                    onClick={() => void openAiReview()}
                    title='灵犀复核（灵犀Agent 对话式复核，可追问；建议层不直接修改统计）'
                  >
                    <Sparkles aria-hidden='true' className='size-3' />
                    灵犀复核
                  </AiButton>
                )}
              </div>
              {hasExecutionData ? (
                <div className='space-y-2'>
                  {/* 轮次 / 设备·API 切换条：吸顶常驻视口（sticky），滚动查看下方长内容时仍可切换；
                      两个轴都只有单值时 Tab 栏自身不渲染，外层不占位 */}
                  {(roundTabs.length > 1 || targetNames.length > 1) && (
                    <div className='bg-background/95 sticky top-0 z-20 -mx-1 space-y-1 rounded-md px-1 py-1.5 backdrop-blur'>
                      {/* 轮次 Tab（第1轮…第N轮 + 整体）；单轮「指标」Tab 不渲染 Tab 栏 */}
                      <RoundTabBar
                        roundTabs={roundTabs}
                        activeTabKey={activeTabKey}
                        onTabKeySelect={(tabKey) => setTabChoice({ caseId, tabKey })}
                      />
                      <TargetTabBar
                        targetNames={targetNames}
                        activeTarget={activeTarget}
                        onSelect={(target) => setTargetChoice({ caseId, target })}
                      />
                    </div>
                  )}
                  {/* 评分指标 / 多轮对话结果 / 执行结果（参考数据、用例参数、评估结果、
                      设备·API 执行结果、时间轴对比、音频时间轴）——V9.7.10 全块（INT-2088）；
                      评分指标恒按全量设备/API 列对比；targetDetail 收窄其下模块 */}
                  {scopedDetail && (
                    <CaseDetailExecutionResults
                      detail={detail}
                      targetDetail={scopedDetail}
                      targets={detail.targets}
                      activeTargetName={activeTarget}
                      currentTab={currentTab}
                      onRoundTabLabelSelect={handleRoundLabelSelect}
                    />
                  )}
                </div>
              ) : (
                <ApiCaseResultSummary
                  results={scopedCaseResults}
                  algorithmResults={detail.algorithmResults}
                />
              )}

              {/* ASR / 翻译参考文本（随目标切换收窄） */}
              {(scopedDetail?.devices ?? []).some((d) => d.asrReference) && (
                <div className='mt-3 grid gap-3 sm:grid-cols-2'>
                  {(scopedDetail?.devices ?? []).map((device) => (
                    <div key={`ref-${device.deviceName}`} className='space-y-2'>
                      {device.asrReference && (
                        <div className='space-y-1'>
                          <p className='text-muted-foreground text-xs'>ASR 参考文本（{device.deviceName}）</p>
                          <p className='bg-muted/40 rounded-md p-3 font-mono text-xs'>
                            {device.asrReference}
                          </p>
                        </div>
                      )}
                      {device.translationReference && (
                        <div className='space-y-1'>
                          <p className='text-muted-foreground text-xs'>翻译参考文本（{device.deviceName}）</p>
                          <p className='bg-muted/40 rounded-md p-3 font-mono text-xs'>
                            {device.translationReference}
                          </p>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {/* 结果音频（INT-1688：detail result_audios，按设备分组；10 §5.2 ①
                  ——**不随轮次 Tab 过滤**，任何 Tab 都显示全部；试听→INT-356 弹窗复用） */}
              {resultAudioGroups.length > 0 && (
                <div className='mt-3 space-y-2'>
                  <p className='text-muted-foreground text-xs'>结果音频</p>
                  {resultAudioGroups.map((group) => (
                    <div key={group.deviceName} className='space-y-1'>
                      <p className='text-xs font-medium'>{group.deviceName}</p>
                      {group.audios.map((audio, index) => (
                        <div
                          key={`${group.deviceName}-${audio.audioName}-${index}`}
                          className='flex items-center gap-2 rounded-lg border px-3 py-2 text-sm'
                        >
                          {/* INT-2090 P3：音频名超长时截断不撑破行宽，title 悬停显完整名 */}
                          <span
                            className='min-w-0 flex-1 truncate font-mono text-xs'
                            title={audio.audioName}
                          >
                            {audio.audioName}
                          </span>
                          <Button
                            variant='ghost'
                            size='sm'
                            className='ml-auto h-6 shrink-0 gap-1 text-xs'
                            onClick={() => void playAudio(audio, 'result')}
                          >
                            <Play aria-hidden='true' className='size-3' />
                            试听
                          </Button>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              )}

              {/* 执行结果音频字段（algorithm_results 的 audio_file 项，V9.7.10 视为结果字段）：
                  按当前 Tab 过滤；轮次只在 chip 上出现一次，label 用原始参数名（不含 @round/@overall） */}
              {visibleResultAudioFields.length > 0 && (
                <div className='mt-3 space-y-1'>
                  <p className='text-muted-foreground text-xs'>执行结果音频</p>
                  {visibleResultAudioFields.map((field, index) => (
                    <div
                      key={`${field.paramCode}-${index}`}
                      className='flex items-center gap-2 rounded-lg border px-3 py-2 text-sm'
                    >
                      {/* INT-2090 P3：字段名（音频 label）超长时截断不撑破行宽，title 悬停显完整名 */}
                      <span
                        className='min-w-0 truncate font-mono text-xs'
                        title={field.label}
                      >
                        {field.label}
                      </span>
                      {field.round != null && (
                        <span className='bg-muted text-muted-foreground shrink-0 rounded px-1 text-[10px]'>
                          第{field.round}轮
                        </span>
                      )}
                      {field.overall && (
                        <span className='bg-muted text-muted-foreground shrink-0 rounded px-1 text-[10px]'>
                          整体
                        </span>
                      )}
                      {field.deviceName && (
                        <span className='text-muted-foreground shrink-0 text-xs'>
                          {field.deviceName}
                        </span>
                      )}
                      <Button
                        variant='ghost'
                        size='sm'
                        className='ml-auto h-6 shrink-0 gap-1 text-xs'
                        onClick={() =>
                          void playAudio(
                            { url: field.url, path: field.path, audioName: field.label },
                            'result'
                          )
                        }
                      >
                        <Play aria-hidden='true' className='size-3' />
                        试听
                      </Button>
                    </div>
                  ))}
                </div>
              )}

              {/* 参考音频（用例输入音频 audio_list；按当前轮次 Tab 过滤） */}
              {currentReferenceAudios.length > 0 && (
                <div className='mt-3 space-y-1'>
                  <p className='text-muted-foreground text-xs'>参考音频（用例输入）</p>
                  {currentReferenceAudios.map((audio, index) => (
                    <div
                      key={`${audio.audioName}-${index}`}
                      className='flex items-center gap-2 rounded-lg border px-3 py-2 text-sm'
                    >
                      {/* INT-2090 P3：音频名超长时截断不撑破行宽，title 悬停显完整名 */}
                      <span
                        className='min-w-0 truncate font-mono text-xs'
                        title={audio.audioName}
                      >
                        {audio.audioName}
                      </span>
                      {audio.round != null && (
                        <span className='bg-muted text-muted-foreground shrink-0 rounded px-1 text-[10px]'>
                          第{audio.round}轮
                        </span>
                      )}
                      <Button
                        variant='ghost'
                        size='sm'
                        className='ml-auto h-6 shrink-0 gap-1 text-xs'
                        onClick={() => void playAudio(audio, 'reference')}
                      >
                        <Play aria-hidden='true' className='size-3' />
                        试听
                      </Button>
                    </div>
                  ))}
                </div>
              )}
            </section>

            {/* ②执行日志（分页 100 条/页，向上滚动触顶自动加载更早日志；展示序旧→新） */}
            <section ref={logSectionRef}>
              <div className='mb-2 flex items-center justify-between'>
                <h4 className='flex items-center gap-1.5 text-sm font-semibold'>
                  <ScrollText aria-hidden='true' className='text-muted-foreground size-4' />
                  执行日志
                </h4>
              </div>
              <div
                ref={logScrollRef}
                className='bg-muted/30 max-h-[400px] overflow-y-auto rounded-lg p-4 font-mono text-xs leading-6'
                onScroll={(e) => {
                  const el = e.currentTarget
                  // 滚动到顶（24px 容差）即自动加载更早的一页
                  if (el.scrollTop <= 24) loadMoreLogs()
                }}
              >
                {logsQuery.isFetching && logEntries.length > 0 && (
                  <p className='text-muted-foreground pb-1 text-center'>正在加载更早日志…</p>
                )}
                {logEntries.length === 0 ? (
                  <p className='text-muted-foreground'>
                    {logsQuery.isLoading
                      ? '日志加载中…'
                      : logsQuery.isError
                        ? '日志加载失败，请稍后重试'
                        : '暂无日志信息'}
                  </p>
                ) : (
                  <>
                    {logEntries.map((entry) => (
                      <div key={entry.id} className='flex items-baseline gap-2'>
                        <span className='text-muted-foreground min-w-[150px] shrink-0 whitespace-nowrap'>
                          {entry.timestamp}
                        </span>
                        <span
                          aria-hidden='true'
                          className={cn(
                            'mt-[7px] size-1.5 shrink-0 rounded-full',
                            entry.level === 'error'
                              ? 'bg-destructive'
                              : entry.level === 'warn'
                                ? 'bg-warning'
                                : 'bg-foreground'
                          )}
                        />
                        <span
                          className={cn(
                            'break-all',
                            entry.level === 'error' && 'text-destructive',
                            entry.level === 'warn' && 'text-warning'
                          )}
                        >
                          {entry.message}
                        </span>
                      </div>
                    ))}
                  </>
                )}
              </div>
              {logsQuery.data && (
                <p className='text-muted-foreground mt-1.5 text-end text-xs'>
                  显示 {logEntries.length} / 共 {logsQuery.data.total} 条
                </p>
              )}
            </section>
          </div>
        )}
      </DialogContent>

      {/* 试听弹窗（INT-356 §5 复用件；INT-1688：url 为预签名地址，真实音频流） */}
      <AudioPlayerModal
        open={playingAudio != null}
        onOpenChange={(next) => {
          if (!next) setPlayingAudio(null)
        }}
        audio={playingAudio ?? undefined}
      />

      {/* 分节①区头「人工复核」入口（10 §5.2）→ 19 §3.2 复核弹窗（结果区真实结果行，无执行结果不开放） */}
      <ManualReviewDialog
        open={manualReviewOpen}
        onOpenChange={setManualReviewOpen}
        taskId={taskId}
        taskName={taskQuery.data?.name}
        caseName={detail?.name}
        results={caseResults}
        evaluationStatus={detail?.evaluationStatus}
      />

      {/* 分节①区头「AI 复核」入口（10 §5.2）→ 灵犀Agent 复核会话（19 §5，可追问） */}
      <AiReviewSessionDialog
        open={aiReviewOpen}
        onOpenChange={setAiReviewOpen}
        taskId={taskId}
        caseId={caseId}
        caseName={detail?.name}
        dimensionIds={aiReviewDimensionIds}
      />

      {/* 下载日志两段 Dialog（文件选择 → 进度） */}
      {logDownload.dialogs}
    </Dialog>
  )
}
