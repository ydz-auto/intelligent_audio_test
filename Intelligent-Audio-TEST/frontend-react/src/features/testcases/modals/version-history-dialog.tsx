/**
 * 用例版本历史弹窗（用例版本化）：
 * - 显式版本：用户主动创建的版本（按日期时间精确到分钟命名），支持查看快照、
 *   与当前工作副本对比、回滚工作副本（可选同时生成新版本）、手动创建新版本；
 * - 审计修订：每次写入自动记录的隐性修订时间线（只读，可查看快照）。
 * 保存用例本身默认只写隐性修订，是否创建显式版本由用户决定。
 */
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Spinner } from '@/components/ui/spinner'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import type {
  TestCaseRevision,
  TestCaseVersion,
  TestCaseVersionDiff,
} from '@/domain/models/testCase'
import {
  createTestCaseVersion,
  fetchTestCaseRevisionDetail,
  fetchTestCaseRevisions,
  fetchTestCaseVersionDetail,
  fetchTestCaseVersionDiff,
  fetchTestCaseVersions,
  rollbackTestCaseVersion,
} from '@/infrastructure/api/testcases-api'
import { formatDateTime } from '@/features/testcases/constants'

const CHANGE_TYPE_LABELS: Record<string, string> = {
  create: '创建',
  update: '保存修改',
  batch_update: '批量修改',
  copy: '复制',
  import: '导入',
  rollback: '回滚',
  baseline: '基线',
  refresh: '刷新参考参数',
}

function changeTypeLabel(type: string | null | undefined): string {
  if (!type) return '修改'
  return CHANGE_TYPE_LABELS[type] ?? type
}

function previewValue(value: unknown): string {
  if (value == null) return '（空）'
  if (typeof value === 'string') {
    return value.length > 160 ? `${value.slice(0, 160)}…` : value
  }
  try {
    const text = JSON.stringify(value)
    return text.length > 160 ? `${text.slice(0, 160)}…` : text
  } catch {
    return String(value)
  }
}

export function VersionHistoryDialog({
  open,
  onOpenChange,
  caseId,
  caseName,
  onChanged,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  caseId: string | null
  caseName?: string
  /** 创建版本/回滚后通知页面刷新用例列表（版本徽章/未打版本标记可能变化） */
  onChanged?: () => void
}) {
  const [tab, setTab] = useState<'versions' | 'revisions'>('versions')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [versions, setVersions] = useState<TestCaseVersion[]>([])
  const [currentVersionId, setCurrentVersionId] = useState<string | null>(null)
  const [currentVersionName, setCurrentVersionName] = useState<string | null>(null)
  const [currentRevisionNo, setCurrentRevisionNo] = useState<number | null>(null)
  const [hasUnversionedChanges, setHasUnversionedChanges] = useState(false)
  const [revisions, setRevisions] = useState<TestCaseRevision[]>([])
  const [newVersionNote, setNewVersionNote] = useState('')
  const [rollbackTarget, setRollbackTarget] = useState<TestCaseVersion | null>(null)
  const [rollbackNote, setRollbackNote] = useState('')
  const [rollbackCreateVersion, setRollbackCreateVersion] = useState(false)
  const [diff, setDiff] = useState<TestCaseVersionDiff | null>(null)
  const [diffTitle, setDiffTitle] = useState('')
  const [selectedSnapshot, setSelectedSnapshot] = useState<{
    title: string
    snapshot: Record<string, unknown>
  } | null>(null)

  const loadAll = useCallback(async () => {
    if (!caseId) return
    setLoading(true)
    try {
      const [versionList, revisionList] = await Promise.all([
        fetchTestCaseVersions(caseId),
        fetchTestCaseRevisions(caseId),
      ])
      setVersions(versionList.items)
      setCurrentVersionId(versionList.currentVersionId)
      setCurrentVersionName(versionList.currentVersionName)
      setCurrentRevisionNo(versionList.currentRevisionNo)
      setHasUnversionedChanges(versionList.hasUnversionedChanges)
      setRevisions(revisionList.items)
    } catch (error) {
      toast.error('加载版本历史失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    } finally {
      setLoading(false)
    }
  }, [caseId])

  useEffect(() => {
    if (!open) return
    setTab('versions')
    setNewVersionNote('')
    setRollbackTarget(null)
    setRollbackNote('')
    setRollbackCreateVersion(false)
    setDiff(null)
    setSelectedSnapshot(null)
    void loadAll()
  }, [open, loadAll])

  const handleCreateVersion = async () => {
    if (!caseId) return
    setBusy(true)
    try {
      const created = await createTestCaseVersion(caseId, {
        note: newVersionNote.trim() || undefined,
      })
      toast.success(`已保存为新版本 ${created.versionName}`)
      setNewVersionNote('')
      await loadAll()
      onChanged?.()
    } catch (error) {
      toast.error('保存为新版本失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    } finally {
      setBusy(false)
    }
  }

  const handleViewVersion = async (version: TestCaseVersion) => {
    if (!caseId) return
    try {
      const detail = await fetchTestCaseVersionDetail(caseId, version.id)
      setSelectedSnapshot({
        title: `版本 ${version.versionName}`,
        snapshot: detail.snapshot ?? {},
      })
    } catch (error) {
      toast.error('查看版本快照失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    }
  }

  const handleDiffWithCurrent = async (version: TestCaseVersion) => {
    if (!caseId) return
    try {
      const result = await fetchTestCaseVersionDiff(caseId, version.id, 'current')
      setDiff(result)
      setDiffTitle(`版本 ${version.versionName} → 当前工作副本`)
    } catch (error) {
      toast.error('对比版本失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    }
  }

  const handleRollback = async () => {
    if (!caseId || !rollbackTarget) return
    setBusy(true)
    try {
      await rollbackTestCaseVersion(caseId, rollbackTarget.id, {
        note: rollbackNote.trim() || undefined,
        createVersion: rollbackCreateVersion,
      })
      toast.success(`已回滚到版本 ${rollbackTarget.versionName}`, {
        description: rollbackCreateVersion ? '并已保存为新版本' : '已记录审计修订，未生成新版本',
      })
      setRollbackTarget(null)
      setRollbackNote('')
      setRollbackCreateVersion(false)
      await loadAll()
      onChanged?.()
    } catch (error) {
      toast.error('回滚失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    } finally {
      setBusy(false)
    }
  }

  const handleViewRevision = async (revision: TestCaseRevision) => {
    if (!caseId) return
    try {
      const detail = await fetchTestCaseRevisionDetail(caseId, revision.revisionNo)
      setSelectedSnapshot({
        title: `修订 r${revision.revisionNo}`,
        snapshot: detail.snapshot ?? {},
      })
    } catch (error) {
      toast.error('查看修订快照失败', {
        description: error instanceof Error ? error.message : '请稍后重试',
      })
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-3xl'>
        <DialogHeader>
          <DialogTitle>版本历史{caseName ? ` · ${caseName}` : ''}</DialogTitle>
          <DialogDescription>
            每次保存都会自动记录隐性审计修订；显式版本由你主动生成，版本名按日期时间精确到分钟。
          </DialogDescription>
        </DialogHeader>

        <div className='text-muted-foreground flex flex-wrap items-center gap-2 text-xs'>
          <span>
            当前版本：{currentVersionName || '未生成版本'}
            {currentRevisionNo != null ? `（修订 r${currentRevisionNo}）` : ''}
          </span>
          {hasUnversionedChanges && (
            <Badge variant='secondary' className='rounded-md px-1.5'>
              存在未生成版本的修改
            </Badge>
          )}
        </div>

        <Tabs value={tab} onValueChange={(v) => setTab(v === 'revisions' ? 'revisions' : 'versions')}>
          <TabsList>
            <TabsTrigger value='versions'>显式版本（{versions.length}）</TabsTrigger>
            <TabsTrigger value='revisions'>审计修订（{revisions.length}）</TabsTrigger>
          </TabsList>
        </Tabs>

        <ScrollArea className='max-h-[420px] min-h-[200px] pr-2'>
          {loading ? (
            <div className='flex items-center justify-center py-10'>
              <Spinner />
            </div>
          ) : tab === 'versions' ? (
            <div className='space-y-3'>
              <div className='flex flex-col gap-2 rounded-lg border p-3 sm:flex-row sm:items-center'>
                <Input
                  value={newVersionNote}
                  onChange={(e) => setNewVersionNote(e.target.value)}
                  placeholder='新版本说明（可选，版本名按当前时间自动生成）'
                  className='h-8 flex-1'
                />
                <Button size='sm' disabled={busy} onClick={() => void handleCreateVersion()}>
                  保存为新版本
                </Button>
              </div>

              {versions.length === 0 && (
                <p className='text-muted-foreground py-6 text-center text-sm'>
                  暂未生成任何显式版本
                </p>
              )}

              {versions.map((version) => {
                const isCurrent =
                  version.id === currentVersionId || version.isCurrent
                return (
                  <div key={version.id} className='space-y-2 rounded-lg border p-3'>
                    <div className='flex flex-wrap items-center gap-2'>
                      <span className='font-mono text-sm font-medium'>
                        {version.versionName}
                      </span>
                      {isCurrent && (
                        <Badge variant='secondary' className='rounded-md px-1.5'>
                          当前版本
                        </Badge>
                      )}
                      <span className='text-muted-foreground text-xs'>
                        修订 r{version.revisionNo}
                      </span>
                      <span className='text-muted-foreground ml-auto text-xs'>
                        {formatDateTime(version.createdAt)}
                      </span>
                    </div>
                    {version.note && (
                      <p className='text-muted-foreground text-xs whitespace-pre-wrap'>
                        {version.note}
                      </p>
                    )}
                    <div className='flex flex-wrap gap-2'>
                      <Button
                        size='sm'
                        variant='outline'
                        onClick={() => void handleViewVersion(version)}
                      >
                        查看快照
                      </Button>
                      <Button
                        size='sm'
                        variant='outline'
                        onClick={() => void handleDiffWithCurrent(version)}
                      >
                        与当前对比
                      </Button>
                      {!isCurrent && (
                        <Button
                          size='sm'
                          variant='outline'
                          className='text-destructive hover:text-destructive'
                          onClick={() => {
                            setRollbackTarget(version)
                            setRollbackNote('')
                            setRollbackCreateVersion(false)
                          }}
                        >
                          回滚到此版本
                        </Button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          ) : (
            <div className='space-y-2'>
              {revisions.length === 0 && (
                <p className='text-muted-foreground py-6 text-center text-sm'>
                  暂无审计修订记录
                </p>
              )}
              {revisions.map((revision) => (
                <div
                  key={`${revision.testCaseId}-${revision.revisionNo}`}
                  className='flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-sm'
                >
                  <span className='font-mono font-medium'>r{revision.revisionNo}</span>
                  <Badge variant='outline' className='rounded-md px-1.5 text-[11px]'>
                    {changeTypeLabel(revision.changeType)}
                  </Badge>
                  {revision.changeSource && (
                    <span className='text-muted-foreground text-xs'>
                      来源：{revision.changeSource}
                    </span>
                  )}
                  {revision.changeNote && (
                    <span className='text-muted-foreground min-w-0 flex-1 truncate text-xs'>
                      {revision.changeNote}
                    </span>
                  )}
                  <span className='text-muted-foreground ml-auto text-xs'>
                    {formatDateTime(revision.createdAt)}
                  </span>
                  <Button
                    size='sm'
                    variant='outline'
                    onClick={() => void handleViewRevision(revision)}
                  >
                    查看快照
                  </Button>
                </div>
              ))}
            </div>
          )}
        </ScrollArea>

        {rollbackTarget && (
          <div className='space-y-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3'>
            <p className='text-sm font-medium'>
              确认将工作副本回滚到版本 {rollbackTarget.versionName}？
            </p>
            <p className='text-muted-foreground text-xs'>
              回滚会覆盖当前工作副本并记录一条审计修订；已有历史版本和已有任务锁定的快照不受影响。
            </p>
            <Input
              value={rollbackNote}
              onChange={(e) => setRollbackNote(e.target.value)}
              placeholder='回滚说明（可选）'
              className='h-8'
            />
            <label className='flex items-center gap-2 text-xs'>
              <Checkbox
                checked={rollbackCreateVersion}
                onCheckedChange={(c) => setRollbackCreateVersion(Boolean(c))}
              />
              回滚后同时保存为新版本
            </label>
            <div className='flex justify-end gap-2'>
              <Button size='sm' variant='outline' onClick={() => setRollbackTarget(null)}>
                取消
              </Button>
              <Button
                size='sm'
                variant='destructive'
                disabled={busy}
                onClick={() => void handleRollback()}
              >
                确认回滚
              </Button>
            </div>
          </div>
        )}

        {diff && (
          <div className='space-y-2 rounded-lg border p-3'>
            <div className='flex items-center justify-between gap-2'>
              <p className='text-sm font-medium'>版本差异：{diffTitle}</p>
              <Button size='sm' variant='ghost' onClick={() => setDiff(null)}>
                收起
              </Button>
            </div>
            {!diff.hasChanges ? (
              <p className='text-muted-foreground text-xs'>两者内容完全一致</p>
            ) : (
              <ScrollArea className='max-h-[200px] pr-2'>
                <div className='space-y-1.5'>
                  {diff.changes.map((change, index) => (
                    <div
                      key={`${change.path}-${index}`}
                      className='rounded-md bg-muted/50 px-2 py-1.5 text-xs'
                    >
                      <p className='font-mono font-medium'>{change.path}</p>
                      <p className='text-muted-foreground break-all'>
                        原值：{previewValue(change.before)}
                      </p>
                      <p className='break-all'>新值：{previewValue(change.after)}</p>
                    </div>
                  ))}
                </div>
              </ScrollArea>
            )}
          </div>
        )}

        {selectedSnapshot && (
          <div className='space-y-2 rounded-lg border p-3'>
            <div className='flex items-center justify-between gap-2'>
              <p className='text-sm font-medium'>{selectedSnapshot.title} · 快照摘要</p>
              <Button size='sm' variant='ghost' onClick={() => setSelectedSnapshot(null)}>
                收起
              </Button>
            </div>
            <div className='text-muted-foreground space-y-1 text-xs'>
              <p>名称：{String(selectedSnapshot.snapshot.name ?? '—')}</p>
              <p>描述：{String(selectedSnapshot.snapshot.description ?? '—')}</p>
              <p>算法类型：{String(selectedSnapshot.snapshot.algorithm_type ?? '—')}</p>
              <p>
                标签：
                {Array.isArray(selectedSnapshot.snapshot.tags)
                  ? (selectedSnapshot.snapshot.tags as unknown[]).join('、') || '无'
                  : '无'}
              </p>
              <p>
                轮次数：
                {Array.isArray(
                  (selectedSnapshot.snapshot.config as { rounds?: unknown[] } | undefined)?.rounds
                )
                  ? (
                      (selectedSnapshot.snapshot.config as { rounds?: unknown[] }).rounds ?? []
                    ).length
                  : 0}
              </p>
              <Textarea
                readOnly
                className='max-h-[160px] font-mono text-[11px]'
                value={JSON.stringify(selectedSnapshot.snapshot, null, 2)}
              />
            </div>
          </div>
        )}

        <DialogFooter>
          <Button variant='outline' onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
