/**
 * 用例日志下载两段流程 Hook（报告入口 / 任务执行详情入口共用）：
 * ① 点击「下载日志」→ 文件选择 Dialog（§4.10a）；
 * ② 确认所选文件 → 打包下载（?files=）+ 真实进度 Dialog（§4.10b）；完成后触发浏览器下载。
 * 任务入口传 taskId（/tasks/{id}/cases/{cid}/logs...），报告入口传 reportId。
 */
import { useState } from 'react'
import { toast } from 'sonner'

import type { ReportLogFile } from '@/domain/models/report'
import { withBasePath } from '@/lib/base-path'
import { downloadCaseLogs, type CaseLogDownloadProgress } from '@/infrastructure/api/reports-api'
import { downloadTaskCaseLogs } from '@/infrastructure/api/test-execution-api'

import { LogDownloadProgressDialog } from './log-download-progress-dialog'
import { LogFileSelectDialog, type LogFileCaseRef } from './log-file-select-dialog'

/** 下载日志进度视图态（§4.10b：由真实下载流计算） */
export interface CaseLogDownloadViewState {
  /** 所选文件数（正在下载日志（{n} 个文件）） */
  fileCount: number
  /** 传输总字节（进度分母；未知为 0 → 不确定进度条） */
  totalSize: number
  /** 已下载字节（传输层，压缩后的 zip 字节） */
  downloaded: number
  /** 下载速度（bytes/s，500ms 采样） */
  speed: number
  /** 是否完成 */
  done: boolean
}

interface UseCaseLogDownloadOptions {
  /** 任务执行详情入口（与 reportId 二选一；同时传入时优先 taskId） */
  taskId?: number
  /** 报告入口 */
  reportId?: number
}

export function useCaseLogDownload(options: UseCaseLogDownloadOptions) {
  const [fileSelectCase, setFileSelectCase] = useState<LogFileCaseRef>()
  const [downloadTarget, setDownloadTarget] = useState<LogFileCaseRef>()
  const [downloadState, setDownloadState] = useState<CaseLogDownloadViewState>()

  /** ① 点击「下载日志」：打开文件选择 Dialog（确认后进入下载） */
  const openLogFileSelect = (target: LogFileCaseRef) => setFileSelectCase(target)

  /** ② 确认所选文件：?files= 打包下载 + 真实进度 Dialog；完成后触发浏览器下载 */
  const startLogDownload = async (files: ReportLogFile[]) => {
    const target = fileSelectCase
    if (!target) return
    setFileSelectCase(undefined)
    // 所选文件大小是未压缩合计，不能当 zip 传输进度的分母；
    // 分母等 onProgress 回传的 Content-Length（压缩后），拿不到则为 0 → 不确定进度条。
    setDownloadTarget(target)
    setDownloadState({
      fileCount: files.length,
      totalSize: 0,
      downloaded: 0,
      speed: 0,
      done: false,
    })
    const onProgress = (progress: CaseLogDownloadProgress) => {
      setDownloadState((prev) =>
        prev
          ? {
              ...prev,
              downloaded: progress.loaded,
              // 只在后端给出传输总量时回写，避免把 0 覆盖成已取得的分母
              totalSize: progress.total > 0 ? progress.total : prev.totalSize,
              speed: progress.speed,
            }
          : prev
      )
    }
    try {
      const names = files.map((f) => f.name)
      const result =
        options.taskId != null
          ? await downloadTaskCaseLogs(options.taskId, target.id, names, onProgress)
          : await downloadCaseLogs(options.reportId ?? 0, target.id, names, onProgress)
      if (result.downloadUrl) {
        // INT-1116：OSS 可用时网关回 presigned JSON 信封，浏览器直连 OSS 预签名 URL
        // 下载（跨源导航，无 CORS 约束；rustfs 需暴露浏览器可达地址）。
        triggerDownload(withBasePath(result.downloadUrl), `case_${target.id}_logs.zip`)
      } else {
        // 本地降级：zip 字节流 Blob → objectURL 下载
        const url = URL.createObjectURL(result.blob)
        triggerDownload(url, `case_${target.id}_logs.zip`)
        URL.revokeObjectURL(url)
      }
      setDownloadState((prev) => (prev ? { ...prev, done: true } : prev))
    } catch (err) {
      setDownloadTarget(undefined)
      setDownloadState(undefined)
      toast.error(err instanceof Error ? err.message : '下载日志失败，请稍后重试')
    }
  }

  const dialogs = (
    <>
      <LogFileSelectDialog
        open={fileSelectCase !== undefined}
        onOpenChange={(open) => {
          if (!open) setFileSelectCase(undefined)
        }}
        reportId={options.reportId}
        taskId={options.taskId}
        caseItem={fileSelectCase}
        onConfirm={(files) => void startLogDownload(files)}
      />
      <LogDownloadProgressDialog
        open={downloadTarget !== undefined}
        onOpenChange={(open) => {
          if (!open) {
            setDownloadTarget(undefined)
            setDownloadState(undefined)
          }
        }}
        caseName={downloadTarget?.name ?? ''}
        fileCount={downloadState?.fileCount ?? 0}
        downloaded={downloadState?.downloaded ?? 0}
        totalSize={downloadState?.totalSize ?? 0}
        speed={downloadState?.speed ?? 0}
        done={downloadState?.done ?? false}
        onComplete={() => {
          setDownloadTarget(undefined)
          setDownloadState(undefined)
          toast.success('日志下载完成')
        }}
      />
    </>
  )

  return { openLogFileSelect, dialogs }
}

/** 触发浏览器下载（<a download> 统一走） */
function triggerDownload(href: string, filename: string): void {
  const anchor = document.createElement('a')
  anchor.href = href
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
}
