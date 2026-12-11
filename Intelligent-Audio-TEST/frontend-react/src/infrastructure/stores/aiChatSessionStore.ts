/**
 * AI 对话会话 store（infrastructure/stores 层；08_AI对话页.md §3.1B/§3.7）：主对话 + 侧边会话两个实例。
 * 主对话 useAiChatSession 走 localStorage（iatp:ai-chat:v1:*），刷新 / 换宿主不丢会话；
 * 浮窗侧边会话 useWorkbenchAiChatSession 照 Codex 侧边对话语义：独立旁路线程、只在内存里，
 * 关窗即弃、不写主对话；上下文由浮窗宿主把主对话最近若干条注入请求前缀。
 * 每个实例只有单写入点（订阅持久化）；侧边会话的 prefs 是内存空实现（写入即丢弃）。
 * URL 契约（§3.7）：/ai-chat?report={id} / /ai-chat?task={id} 首访无存档时绑定一次上下文
 * （同上下文沿用已存 config 保持会话；换上下文按 URL 重建）。
 *
 * INT-1936：上下文名称改由真实接口解析（报告 GET /reports/{id}、任务 GET /tasks/{id}），
 * 不再引用 infrastructure/mock/ai-chat-mock——生产路径上的假报告名会让用户在真实 id
 * 上看到演示名称。接口未命中 / 失败时降级为「报告 #id」/「任务 #id」并把
 * contextStatus 置 failed（页面据此标失败态），绝不回落到 mock 表。
 */
import { create } from 'zustand'

import type { ChatConfig, ChatMessage, ReportContextType } from '@/domain/models/aiChat'
import type {
  StudioDocumentFocus,
  StudioExportArtifact,
} from '@/domain/models/report-studio'
import { DEFAULT_CONFIG } from '@/features/ai-chat/constants'
import { fetchReportDetail } from '@/infrastructure/api/reports-api'
import { fetchTaskDetail } from '@/infrastructure/api/tasks-list-api'
import {
  MAX_STORED_ARTIFACTS,
  aiChatPrefs,
  createEphemeralAiChatPrefs,
  type AiChatPrefs,
} from '@/infrastructure/storage/aiChatPrefs'
import { isLocalChatRunActive } from '@/infrastructure/storage/ai-chat-tab-sync'

/** URL 契约上下文（§3.7：/ai-chat?report={id} / /ai-chat?task={id} / /ai-chat?reviewTask={id}&reviewCase={caseId}） */
export type AiChatInitialContext = {
  report?: string
  task?: string
  /** AI 复核会话「展开到 /ai-chat」进入态（08 §3.7 URL 契约扩展） */
  reviewTask?: string
  reviewCase?: string
  /** 灵犀分析「追问」进入态（分析结论已并入主对话，只绑定任务上下文 + 预填追问指令） */
  analysisTask?: string
  analysisCase?: string
}

/**
 * URL 上下文名称的解析状态（INT-1936）：
 * - idle：本次没有 URL 上下文（裸入口 / 浮窗），页头不显上下文条；
 * - loading：已按请求 id 绑定降级名，真实名称解析中；
 * - resolved：真实接口返回了名称；
 * - failed：接口未命中（404）或失败，保留「报告 #id」/「任务 #id」并由页面标失败态。
 */
export type AiChatContextStatus = 'idle' | 'loading' | 'resolved' | 'failed'

/** 取不到真实名称时的降级名（INT-1936；不回落 mock 表） */
export const CONTEXT_FALLBACK_LABEL: Record<
  'report' | 'task',
  (id: number) => string
> = {
  report: (id) => `报告 #${id}`,
  task: (id) => `任务 #${id}`,
}

/** URL 请求的上下文（报告 / 任务两类，id 已归一为数字） */
type RequestedContext = { kind: 'report' | 'task'; id: number }

/** 解析 URL 上下文 id（报告优先，其次任务 / 复核任务；非数字视为无上下文） */
function parseRequestedContext(
  context?: AiChatInitialContext
): RequestedContext | null {
  const report = context?.report
  const reportId = Number(report)
  if (report && Number.isFinite(reportId)) return { kind: 'report', id: reportId }

  const task = context?.task
  const taskId = Number(task)
  if (task && Number.isFinite(taskId)) return { kind: 'task', id: taskId }

  const reviewTask = context?.reviewTask
  const reviewTaskId = Number(reviewTask)
  if (reviewTask && Number.isFinite(reviewTaskId)) {
    return { kind: 'task', id: reviewTaskId }
  }

  const analysisTask = context?.analysisTask
  const analysisTaskId = Number(analysisTask)
  if (analysisTask && Number.isFinite(analysisTaskId)) {
    return { kind: 'task', id: analysisTaskId }
  }
  return null
}

/** 已存 config 是否就是本次请求的上下文（同上下文保持会话，不同则按 URL 重建） */
function isSameContext(saved: ChatConfig, requested: RequestedContext): boolean {
  if (saved.reportContextId !== String(requested.id)) return false
  const savedIsTask = saved.reportContextType === 'task_context'
  return requested.kind === 'task' ? savedIsTask : !savedIsTask
}

/**
 * 同步初始 config（§3.7）：无 URL 上下文用存档，同上下文沿用存档；
 * 换上下文时保留用户的模型/供应商选择，上下文名先落降级名，真实名称随后异步补。
 */
function buildInitialConfig(
  prefs: AiChatPrefs,
  context?: AiChatInitialContext
): ChatConfig {
  const saved = prefs.loadConfig()
  const requested = parseRequestedContext(context)
  if (!requested) return saved ?? { ...DEFAULT_CONFIG }
  if (saved && isSameContext(saved, requested)) return saved

  return {
    providerId: saved?.providerId,
    modelId: saved?.modelId,
    reportContextId: String(requested.id),
    reportContextLabel: CONTEXT_FALLBACK_LABEL[requested.kind](requested.id),
    reportContextType: requested.kind === 'task' ? 'task_context' : undefined,
  }
}

/** 报告类型 → 上下文类型（benchmark 归入测试报告口径；报告类型枚举见 domain/models/report） */
function toReportContextType(type: string | undefined): ReportContextType {
  return type === 'comparison' || type === 'secondary_comparison' ? type : 'task'
}

/** 真实接口解析上下文名称：label 为 null 表示接口返回了空名称（按未取到处理） */
async function resolveContextConfig(
  requested: RequestedContext
): Promise<{ label: string | null; type: ReportContextType }> {
  if (requested.kind === 'task') {
    const task = await fetchTaskDetail(requested.id)
    const name = task.name?.trim() ?? ''
    return { label: name || null, type: 'task_context' }
  }
  const report = await fetchReportDetail(requested.id)
  const name = report.name?.trim() ?? ''
  return { label: name || null, type: toReportContextType(report.type) }
}

type UpdateMessagesFn = (updater: (prev: ChatMessage[]) => ChatMessage[]) => void

type AiChatSessionState = {
  config: ChatConfig
  messages: ChatMessage[]
  /**
   * 平台 Agent 服务端会话 id（INT-2507）。两形态（整页 / 浮窗）与刷新后共用这一份：
   * 此前挂在宿主组件 ref 上，展开整页或刷新即丢，Agent 会按新会话从零回答。
   */
  agentSessionId: string | null
  /** 平台 Agent 最近一轮 run id（进行中时供宿主挂载后核对；终态清空） */
  agentRunId: string | null
  /** 已应用的 URL 上下文 id（§3.7 首访/换上下文应用一次；防重复 set） */
  appliedContextKey?: string
  /** URL 上下文名称解析状态（INT-1936；页面据此标失败态） */
  contextStatus: AiChatContextStatus
  /**
   * 其他标签页换绑会话的版本号（本页跟随远端切换时 +1）：
   * 平台 run store 订阅它来清掉上一会话残留的审批 / 时间线 / 终态面板，
   * 本页自己发起的换绑不会 +1（不能误伤在办 run）。
   */
  remoteSessionRevision: number
  /** 本地会话快照（IndexedDB）载入中：页面显示骨架而不是空态 */
  conversationLoading: boolean
  /**
   * 文档预览焦点：产物卡「查看文档」或 Agent 导出结果写入，
   * 页面据此展开右侧文档面板并定位到该文档（不持久化）。
   */
  studioFocus: StudioDocumentFocus | null
  openStudioDocument: (focus: StudioDocumentFocus) => void
  /**
   * 当前会话的导出产物索引：消息里的 toolCalls 不落服务端，
   * 刷新 / 服务端历史回填后靠这份索引补产物卡。
   */
  sessionArtifacts: StudioExportArtifact[]
  rememberArtifact: (artifact: StudioExportArtifact) => void
  updateMessages: UpdateMessagesFn
  updateConfig: <K extends keyof ChatConfig>(key: K, value: ChatConfig[K]) => void
  clearMessages: () => void
  /**
   * 「沉淀为 Skill」建议卡「忽略」（INT-2584）：只把该条消息上的建议清掉（卡片消失），
   * 不发请求、不落服务端；随既有消息持久化一起保存，刷新后该消息回到无卡片状态。
   */
  dismissSkillSuggestion: (messageKey: string) => void
  /** 绑定 / 结束平台 Agent 会话（null 结束；下次发送新建会话） */
  setAgentSession: (sessionId: string | null) => void
  /**
   * 切到历史会话（原子换绑会话 + 载入该会话的本地快照）：
   * 不再先清空消息再换会话——那样会把刚离开的会话本地存档写成空列表。
   * 返回的 promise 在本地快照载入完成后 resolve。
   */
  switchSession: (sessionId: string | null) => Promise<void>
  /** 等当前会话的本地快照载入完成（run store 恢复前先等它，避免服务端历史抢占工具卡） */
  waitForConversation: () => Promise<void>
  /** 记录 / 清空当前 run id */
  setAgentRunId: (runId: string | null) => void
  /** URL 契约（§3.7）：绑定 report/task 上下文（同上下文沿用存档保持会话；名称走真实接口解析） */
  applyInitialContext: (context?: AiChatInitialContext) => void
}

export type AiChatSessionStore = ReturnType<typeof createAiChatSessionStore>

/**
 * 创建一份会话 store。prefs 决定会话 id / 消息 / config 的落地方式：
 * 主对话用 localStorage，侧边会话用内存空实现（关窗即弃）。
 */
export function createAiChatSessionStore(prefs: AiChatPrefs) {
  /** 启动时还原平台 Agent 会话（INT-2507：刷新后续用同一服务端会话） */
  const storedAgentSession = prefs.loadAgentSession()
  const storedSessionId = storedAgentSession?.sessionId ?? null
  /**
   * 本地已见快照水位（savedAt）：跨标签写入栅栏用——别的窗口已经写过更新的快照时，
   * 本窗口不拿旧列表覆盖（在办 run 的宿主 / 用户主动删改除外）。
   */
  let baseSavedAt = 0
  /** 正在应用其他标签页的快照：这次变化不回写、不广播（防止互相回声覆盖） */
  let applyingRemote = false
  /** 本地快照载入令牌：切会话 / 远端跟随会作废上一次在途载入 */
  let hydrateToken = 0
  /** 当前会话本地快照的载入 promise（run store 恢复前先等它） */
  let conversationReady: Promise<void> = Promise.resolve()

  const store = create<AiChatSessionState>()((set, get) => {
  /**
   * 真实名称解析（INT-1936）：响应回来时若上下文已切换（appliedContextKey 变化）则丢弃，
   * 避免慢请求把上一份报告名写到当前会话上。
   */
  const resolveContext = async (
    requested: RequestedContext,
    contextKey: string
  ): Promise<void> => {
    try {
      const resolved = await resolveContextConfig(requested)
      if (get().appliedContextKey !== contextKey) return
      set((state) => ({
        config: {
          ...state.config,
          ...(resolved.label ? { reportContextLabel: resolved.label } : {}),
          reportContextType: resolved.type,
        },
        contextStatus: resolved.label ? 'resolved' : 'failed',
      }))
    } catch {
      // 404 / 无权限 / 网络失败：保留降级名，标失败态（不回落 mock 表）
      if (get().appliedContextKey !== contextKey) return
      set({ contextStatus: 'failed' })
    }
  }

  return {
    config: prefs.loadConfig() ?? { ...DEFAULT_CONFIG },
    // 消息快照在 IndexedDB 里异步载入（见下方 hydrateConversation）；先渲染骨架
    messages: [],
    agentSessionId: storedSessionId,
    agentRunId: storedAgentSession?.runId ?? null,
    appliedContextKey: undefined,
    contextStatus: 'idle',
    remoteSessionRevision: 0,
    conversationLoading: true,
    studioFocus: null,
    openStudioDocument: (focus) => set({ studioFocus: { ...focus } }),
    sessionArtifacts: aiChatPrefs.loadArtifacts(storedAgentSession?.sessionId ?? null),
    rememberArtifact: (artifact) => {
      const current = get().sessionArtifacts
      const exists = current.some((item) => item.exportId === artifact.exportId)
      const next = exists
        ? current.map((item) =>
            item.exportId === artifact.exportId ? artifact : item
          )
        : [...current, artifact].slice(-MAX_STORED_ARTIFACTS)
      set({ sessionArtifacts: next })
      const sessionId = get().agentSessionId
      // 产物是交付物：即使浮窗会话本身是内存态（关窗即弃），产物索引也落本地，
      // 刷新 / 重开宿主后仍能按 session id 找回下载与预览入口。
      if (sessionId) aiChatPrefs.saveArtifacts(sessionId, next)
    },
    updateMessages: (updater) =>
      set((state) => ({ messages: updater(state.messages) })),
    updateConfig: (key, value) =>
      set((state) => ({ config: { ...state.config, [key]: value } })),
    clearMessages: () => set({ messages: [] }),
    dismissSkillSuggestion: (messageKey) => {
      const target = get().messages.find(
        (message) => message.key === messageKey && message.skillSuggestion
      )
      // 已经不在（重复点击 / 消息被截断）时不动 store，避免无意义的消息重写与持久化
      if (!target) return
      set((state) => ({
        messages: state.messages.map((message) =>
          message.key === messageKey
            ? { ...message, skillSuggestion: undefined }
            : message
        ),
      }))
    },
    setAgentSession: (sessionId) =>
      set({
        agentSessionId: sessionId,
        agentRunId: sessionId ? get().agentRunId : null,
        sessionArtifacts: prefs.loadArtifacts(sessionId),
      }),
    switchSession: (sessionId) => {
      applyingRemote = true
      set({
        agentSessionId: sessionId,
        agentRunId: null,
        messages: [],
        sessionArtifacts: prefs.loadArtifacts(sessionId),
      })
      applyingRemote = false
      baseSavedAt = 0
      // 旧会话的本地快照保持原样（切回来还能看到产物卡），只更新「当前会话」绑定
      prefs.saveAgentSession(sessionId ? { sessionId, runId: null } : null)
      prefs.publishCrossTab({ type: 'session', sessionId, runId: null })
      // 消息快照在 IndexedDB 里：异步载入，载入前页面显示骨架
      conversationReady = hydrateConversation(sessionId, true)
      return conversationReady
    },
    waitForConversation: () => conversationReady,
    setAgentRunId: (runId) => set({ agentRunId: runId }),
    applyInitialContext: (context) => {
      if (
        !context?.report &&
        !context?.task &&
        !context?.reviewTask &&
        !context?.analysisTask
      ) {
        return
      }
      const requestedId =
        context.report ?? context.task ?? context.reviewTask ?? context.analysisTask
      if (get().appliedContextKey === requestedId) return
      const requested = parseRequestedContext(context)
      set({
        config: buildInitialConfig(prefs, context),
        appliedContextKey: requestedId,
        contextStatus: requested ? 'loading' : 'idle',
      })
      if (requested) void resolveContext(requested, requestedId ?? String(requested.id))
    },
  }
  })

  // 单写入点持久化（§3.7）：messages 500ms 防抖、config 即时；一条会话一条记录，
  // 两个窗口打开不同会话时互不覆盖（照 newAPI ai-chat 的会话记录口径）。
  let messageSaveTimer: number | null = null

  /**
   * 载入某会话的本地快照（IndexedDB 异步）：`replace=false` 时只在消息仍为空时回填，
   * 避免覆盖服务端历史或用户刚发出的消息；`replace=true`（切会话）时以本地快照为准。
   */
  const hydrateConversation = async (
    sessionId: string | null,
    replace: boolean
  ): Promise<void> => {
    const token = ++hydrateToken
    store.setState({ conversationLoading: true })
    try {
      const snapshot = await prefs.loadConversation(sessionId)
      if (token !== hydrateToken) return
      if (store.getState().agentSessionId !== sessionId) return
      if (snapshot) baseSavedAt = Math.max(baseSavedAt, snapshot.savedAt)
      if (!replace && store.getState().messages.length > 0) return
      applyingRemote = true
      store.setState({ messages: snapshot?.messages ?? [] })
      applyingRemote = false
    } finally {
      if (token === hydrateToken) store.setState({ conversationLoading: false })
    }
  }

  /** 落盘当前消息到「当前会话」快照，并广播给其他标签页（跨窗口镜像） */
  const persistMessages = async (
    messages: ChatMessage[],
    force = false
  ): Promise<void> => {
    const sessionId = store.getState().agentSessionId
    const remoteSavedAt = await prefs.loadConversationSavedAt(sessionId)
    // 写入栅栏：别的窗口写过更新的快照，而本页没有在办 run、也不是用户主动删改（force）时，
    // 承认对方更新、不覆盖——被动标签页不拿旧列表夺写（在跑的标签页说了算）。
    if (!force && !isLocalChatRunActive() && remoteSavedAt > baseSavedAt) {
      baseSavedAt = remoteSavedAt
      return
    }
    const savedAt = await prefs.saveConversation(sessionId, messages)
    // 写期间换了会话（切历史 / 新建）：这条旧写不推进水位、不广播
    if (store.getState().agentSessionId !== sessionId) return
    baseSavedAt = savedAt
    prefs.publishCrossTab({ type: 'conversation', sessionId, savedAt })
  }

  /** 立即落盘当前消息列表，并撤掉待写的防抖定时器（INT-2665） */
  const flushMessages = (): void => {
    if (messageSaveTimer !== null) {
      window.clearTimeout(messageSaveTimer)
      messageSaveTimer = null
    }
    void persistMessages(store.getState().messages)
  }

  store.subscribe((state, prev) => {
    // 正在应用其他标签页的快照：不回写、不广播，避免两页来回覆盖
    if (applyingRemote) return
    if (state.messages !== prev.messages) {
      if (messageSaveTimer !== null) window.clearTimeout(messageSaveTimer)
      // 列表变短（删除消息 / 编辑重发的截断重建）立即落盘（INT-2665）：500ms 防抖窗口内
      // 刷新或关标签页，本地存档还停在旧列表；服务端已隐藏（删除）的消息被旧存档占位后，
      // 刷新恢复只在本地消息为空时才用服务端历史回填（hydrateRestoredMessages），
      // 于是「删了又回来」并且此后每次刷新都还在。即时写与防抖写语义一致，只是提前落盘。
      if (state.messages.length < prev.messages.length) {
        messageSaveTimer = null
        void persistMessages(state.messages, true)
      } else {
        messageSaveTimer = window.setTimeout(() => {
          void persistMessages(store.getState().messages)
        }, 500)
      }
    }
    if (state.config !== prev.config) {
      prefs.saveConfig(state.config)
    }
    // 会话换绑（新建 / 结束）：消息随会话迁移（草稿 → 新建会话），并同步给其他标签页
    if (state.agentSessionId !== prev.agentSessionId) {
      baseSavedAt = 0
      if (state.messages.length > 0) {
        void prefs
          .saveConversation(state.agentSessionId, state.messages)
          .then((savedAt) => {
            if (store.getState().agentSessionId === state.agentSessionId) {
              baseSavedAt = savedAt
            }
          })
      }
      prefs.saveAgentSession(
        state.agentSessionId
          ? { sessionId: state.agentSessionId, runId: state.agentRunId }
          : null
      )
      prefs.publishCrossTab({
        type: 'session',
        sessionId: state.agentSessionId,
        runId: state.agentRunId,
      })
    } else if (state.agentRunId !== prev.agentRunId) {
      // 平台 Agent 会话 id / run id 随会话持久化（INT-2507）：刷新后仍能续用 / 核对
      prefs.saveAgentSession(
        state.agentSessionId
          ? { sessionId: state.agentSessionId, runId: state.agentRunId }
          : null
      )
      // 同会话的 run 起止也同步给其他窗口（文档面板 / 进度读取的 run id 保持一致）
      if (state.agentSessionId) {
        prefs.publishCrossTab({
          type: 'session',
          sessionId: state.agentSessionId,
          runId: state.agentRunId,
        })
      }
    }
  })

  /** 跟随其他标签页的会话切换：换绑并载入该会话的本地快照 */
  const adoptRemoteSession = async (event: {
    sessionId: string | null
    runId: string | null
  }): Promise<void> => {
    if (
      store.getState().agentSessionId === event.sessionId &&
      store.getState().agentRunId === event.runId
    ) {
      return
    }
    if (messageSaveTimer !== null) {
      window.clearTimeout(messageSaveTimer)
      messageSaveTimer = null
    }
    applyingRemote = true
    store.setState({
      agentSessionId: event.sessionId,
      agentRunId: event.runId,
      messages: [],
      sessionArtifacts: prefs.loadArtifacts(event.sessionId),
      // 远端换绑：通知 run store 清掉上一会话残留的审批 / 时间线
      remoteSessionRevision: store.getState().remoteSessionRevision + 1,
    })
    applyingRemote = false
    baseSavedAt = 0
    conversationReady = hydrateConversation(event.sessionId, true)
    await conversationReady
  }

  /** 跟随其他标签页的会话快照更新（比本页水位新才落） */
  const adoptRemoteConversation = async (
    sessionId: string | null,
    savedAt: number
  ): Promise<void> => {
    if (savedAt <= baseSavedAt) return
    if (store.getState().agentSessionId !== sessionId) return
    if (messageSaveTimer !== null) {
      window.clearTimeout(messageSaveTimer)
      messageSaveTimer = null
    }
    const snapshot = await prefs.loadConversation(sessionId)
    if (!snapshot) return
    if (store.getState().agentSessionId !== sessionId) return
    applyingRemote = true
    baseSavedAt = Math.max(baseSavedAt, snapshot.savedAt)
    store.setState({ messages: snapshot.messages })
    applyingRemote = false
  }

  /**
   * 跟随其他标签页（照「同一个会话两个窗口互相看到」）：会话切换 / 快照更新时同步本页。
   * 本页有在办 run 时以本页为准，不被远端覆盖。
   */
  prefs.subscribeCrossTab((event) => {
    if (isLocalChatRunActive()) return
    if (event.type === 'session') {
      void adoptRemoteSession(event)
      return
    }
    void adoptRemoteConversation(event.sessionId, event.savedAt)
  })

  // 启动时异步载入当前会话的本地快照（IndexedDB）；载入前页面显示骨架
  conversationReady = hydrateConversation(storedSessionId, false)

  // 页面隐藏 / 卸载前冲刷待写消息（INT-2665 兜底）：防抖窗口内关闭标签页、刷新或切后台
  // 被回收时，最新列表不会丢；侧边会话的 prefs 是内存空实现，这里天然是 no-op。
  if (typeof window !== 'undefined') {
    window.addEventListener('pagehide', flushMessages)
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') flushMessages()
    })
  }

  return store
}

/** 整页 `/ai-chat` 主对话（localStorage 持久化） */
export const useAiChatSession = createAiChatSessionStore(aiChatPrefs)
/** 浮窗侧边会话（内存态，关窗即弃；独立于主对话的旁路线程） */
export const useWorkbenchAiChatSession = createAiChatSessionStore(
  createEphemeralAiChatPrefs()
)
