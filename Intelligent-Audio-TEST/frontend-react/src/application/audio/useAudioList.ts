/**
 * 音频管理页 query hooks（application 层；16_设备域.md §10 组件树落位）。
 * queryKey 前缀 ['audios'] / ['audio-tags'] / ['audio-folder-tree']；
 * 增删改/批量/URL导入后 invalidate 自动刷新列表与统计。
 * INT-645 已切真实后端（audios-api 经 client.ts）。INT-1216：列表改服务端分页——
 * 页面按 page/perPage + scalar facet 服务端过滤；标签按「每标签独立 OR/AND」
 * 组装为 [{name, mode}] 下发，由后端 AND 全命中 + OR 任一 + 交集过滤。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  batchActionAudios,
  batchUpdateAnnotations,
  convertAudio,
  deleteAudio,
  fetchAudioTags,
  fetchAudios,
  fetchFolderTree,
  updateAudioMetadata,
  urlImportAudios,
  type AudioBatchAction,
  type BatchAnnotationItem,
} from '@/infrastructure/api/audios-api'
import { fetchTagsByCategory } from '@/infrastructure/api/tags-api'
import type { AudioAsset, AudioConvertOptions } from '@/domain/models/audio'

/** 全量行单次拉取上限（仅用于需要跨页完整行集的场景：OR 标签客户端过滤 / 文件夹视图 / 批量标注文件名匹配） */
const FETCH_ALL_PER_PAGE = 10_000

export interface AudioListQueryOptions {
  page?: number
  perPage?: number
  search?: string
  format?: string | null
  audioType?: string | null
  sampleRate?: string | null
  duration?: 'short' | 'medium' | 'long' | null
  tags?: string[]
  /** 每个标签独立的匹配模式（V9.7.10 口径）：'or' = 满足任一；未设/and = 满足所有 */
  tagModes?: Record<string, 'or' | 'and'>
  /** 可见性筛选（shared/private；null = 全部，INT-2197 服务端参数） */
  visibility?: 'shared' | 'private' | null
  /** 全局算法筛选（服务端 algorithm_type） */
  algorithmType?: string | null
  /** 跨页完整行集（文件夹视图 / 批量标注匹配）；置 true 时按 page=1&per_page=全部 拉取 */
  allRows?: boolean
  /** 查询启用（批量标注弹窗懒加载，避免页面常驻时多拉一份全量） */
  enabled?: boolean
}

/** 音频列表（含 data.stats；列表/统计/批量浮条共用；INT-1216 服务端分页） */
export function useAudioList(options: AudioListQueryOptions = {}) {
  const allRows = options.allRows ?? false
  // V9.7.10 口径：每个标签自带模式，后端按 AND 全命中 + OR 任一 + 交集过滤（服务端）
  const tags =
    options.tags && options.tags.length > 0
      ? options.tags.map((name) =>
          options.tagModes?.[name] === 'or' ? { name, mode: 'or' as const } : name
        )
      : undefined
  const page = allRows ? 1 : (options.page ?? 1)
  const perPage = allRows ? FETCH_ALL_PER_PAGE : (options.perPage ?? 20)

  return useQuery({
    queryKey: [
      'audios',
      {
        page,
        perPage,
        keyword: options.search || undefined,
        format: options.format ?? undefined,
        audioType: options.audioType ?? undefined,
        sampleRate: options.sampleRate ? Number(options.sampleRate) : undefined,
        duration: options.duration ?? undefined,
        tags,
        visibility: options.visibility ?? undefined,
        algorithmType: options.algorithmType || undefined,
      },
    ],
    queryFn: ({ signal }) =>
      fetchAudios({
        page,
        perPage,
        keyword: options.search || undefined,
        format: options.format ?? undefined,
        audioType: options.audioType ?? undefined,
        sampleRate: options.sampleRate ? Number(options.sampleRate) : undefined,
        duration: options.duration ?? undefined,
        tags,
        visibility: options.visibility ?? undefined,
        algorithmType: options.algorithmType || undefined,
        signal,
      }),
    enabled: options.enabled,
    staleTime: 30_000,
    placeholderData: (prev) => prev,
  })
}

/** 标签 facet 选项（GET /audios/tags） */
export function useAudioTags() {
  return useQuery({
    queryKey: ['audio-tags'],
    queryFn: ({ signal }) => fetchAudioTags({ signal }),
    staleTime: 5 * 60_000,
  })
}

/** 标签分类分组（GET /tags/by-category；仅用于标签 facet 的分组展示，需 tag:read 权限，
 * 无权限时不请求、全部标签落「未分类」） */
export function useAudioTagGroups(enabled = true) {
  return useQuery({
    queryKey: ['tags', 'by-category'],
    queryFn: ({ signal }) => fetchTagsByCategory({ signal }),
    staleTime: 5 * 60_000,
    enabled,
  })
}

/** 文件夹树（§5.5；左树）。
 * 默认懒加载（enabled=false）：列表视图不展示树，folder-tree 后端每次全量扫描
 * 音频路径构建 depth=10 树，进页面即拉会白扫全表；切到 folder 视图才请求。 */
export function useFolderTree(enabled = false) {
  return useQuery({
    queryKey: ['audio-folder-tree'],
    queryFn: ({ signal }) => fetchFolderTree({ signal }),
    staleTime: 5 * 60_000,
    enabled,
  })
}

/** 增删改/批量/转换/URL 导入（聚合 CRUD + invalidate） */
export function useAudioMutations() {
  const queryClient = useQueryClient()

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['audios'] })
  }

  const remove = useMutation({
    mutationFn: (id: number) => deleteAudio(id),
    onSuccess: invalidate,
  })

  const saveMetadata = useMutation({
    mutationFn: ({ id, patch }: { id: number; patch: Partial<AudioAsset> }) =>
      updateAudioMetadata(id, patch),
    onSuccess: invalidate,
  })

  const convert = useMutation({
    mutationFn: ({ id, options }: { id: number; options: AudioConvertOptions }) =>
      convertAudio(id, options),
    onSuccess: invalidate,
  })

  const batch = useMutation({
    mutationFn: ({
      action,
      ids,
      tags,
      targetFolder,
      renameRule,
      property,
      propertyValue,
    }: {
      action: AudioBatchAction
      ids: number[]
      /** 批量设置标签（batch-action tags）时传入，替换选中音频原有标签 */
      tags?: string[]
      /** 批量移动/复制目标文件夹（batch-action move/copy） */
      targetFolder?: string
      /** 批量重命名统一规则前缀（batch-action rename） */
      renameRule?: string
      /** 批量修改属性名（batch-action modify-properties：metadata / audio-type / spl） */
      property?: string
      /** 批量修改属性值（batch-action modify-properties：metadata 为字段字典、audio-type 为类型值） */
      propertyValue?: unknown
    }) =>
      batchActionAudios(action, ids, {
        tags,
        targetFolder,
        renameRule,
        property,
        propertyValue,
      }),
    onSuccess: invalidate,
  })

  const urlImport = useMutation({
    mutationFn: ({
      urls,
      audioType,
      algorithmType,
    }: {
      urls: string[]
      audioType: string
      algorithmType?: string | null
    }) => urlImportAudios(urls, audioType, algorithmType),
    onSuccess: invalidate,
  })

  const batchAnnotations = useMutation({
    mutationFn: (payload?: {
      items?: BatchAnnotationItem[]
      algorithmType?: string
      refreshTestCases?: boolean
    }) => batchUpdateAnnotations(payload),
    onSuccess: invalidate,
  })

  return {
    remove,
    saveMetadata,
    convert,
    batch,
    urlImport,
    batchAnnotations,
    invalidate,
  }
}
