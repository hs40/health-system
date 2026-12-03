import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../api/client'
import type { AuditEvent, HealthResponse, SyncStatusResponse, TaskRun } from '../api/types'
import { Page, Section } from '../components/ui/layout'
import { DateNav } from '../components/ui/DateNav'
import { StatusPill } from '../components/Badges'
import { SystemConfigSection } from '../components/ops/SystemConfigSection'
import { todayISO } from '../lib/date'

function fmt(ts?: string | null): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleString('zh-CN', { hour12: false })
}

const DATASET_LABELS: Record<string, string> = {
  daily_summary: '日汇总 (daily_summary)',
  sleep: '睡眠 (sleep)',
  hrv: 'HRV (hrv)',
  spo2: '血氧 (spo2)',
  respiration: '呼吸 (respiration)',
  weight: '体重 (weight)',
  activities: '运动活动 (activities)',
  fit_json: 'FIT 明细 JSON',
  fit_jsonl: 'FIT 逐秒流 JSONL',
  environment: '环境天气 (environment)',
}

const AUDIT_CATEGORY_LABEL: Record<string, string> = {
  plan_version: '计划版本',
  plan_override: '人工调整',
  safety_block: '安全拦截',
  sync: '数据同步',
  general_tech: '系统技术',
  config: '系统配置',
}

type OpsTab = 'all' | 'config' | 'health' | 'sync' | 'tasks' | 'audit'
type TaskFilter = 'all' | 'failed' | 'success'
type AuditFilter = 'all' | 'plan' | 'safety' | 'tech'

const TABS: { key: OpsTab; label: string }[] = [
  { key: 'all', label: '全部概览' },
  { key: 'config', label: '模型与数据源' },
  { key: 'health', label: '系统健康' },
  { key: 'sync', label: '数据同步' },
  { key: 'tasks', label: '任务记录' },
  { key: 'audit', label: '审计日志' },
]

interface SyncResponse {
  accepted: boolean
  date: string
  sync: { status: string; written: string[]; skipped: string[]; missing: string[]; errors: Record<string, string> }
  report?: {
    priority: string | null
    data_state: string | null
    triggered_rules: string[]
    quality: string
  }
}

export default function OpsPage() {
  const qc = useQueryClient()
  const [day, setDay] = useState<string>(todayISO())
  const [message, setMessage] = useState<string | null>(null)
  const [tab, setTab] = useState<OpsTab>('all')
  const [taskFilter, setTaskFilter] = useState<TaskFilter>('all')
  const [taskLimit, setTaskLimit] = useState(15)
  const [auditFilter, setAuditFilter] = useState<AuditFilter>('all')
  const [auditLimit, setAuditLimit] = useState(15)

  const health = useQuery<HealthResponse, ApiError>({
    queryKey: ['health'],
    queryFn: () => api.get<HealthResponse>('/api/ops/health'),
    refetchInterval: 15000,
  })
  const tasks = useQuery<{ tasks: TaskRun[] }, ApiError>({
    queryKey: ['tasks'],
    queryFn: () => api.get<{ tasks: TaskRun[] }>('/api/ops/tasks?limit=100'),
  })
  const audit = useQuery<{ events: AuditEvent[] }, ApiError>({
    queryKey: ['audit'],
    queryFn: () => api.get<{ events: AuditEvent[] }>('/api/ops/audit?limit=100'),
  })
  const syncStatus = useQuery<SyncStatusResponse, ApiError>({
    queryKey: ['syncStatus'],
    queryFn: () => api.get<SyncStatusResponse>('/api/ops/sync-status'),
    refetchInterval: 30000,
  })

  const sync = useMutation<SyncResponse, ApiError, string>({
    mutationFn: (d: string) => api.post<SyncResponse>('/api/ops/sync', { mode: 'incremental', date: d }),
    onSuccess: (data) => {
      const errs = Object.keys(data.sync.errors || {}).length
      setMessage(
        `同步完成（${data.date}）：${data.sync.status}，新写入 ${data.sync.written.length}，` +
          `跳过 ${data.sync.skipped.length}，缺失 ${data.sync.missing.length}，错误 ${errs}` +
          (data.report
            ? ` · 优先级 ${data.report.priority ?? '—'}（${data.report.data_state ?? '—'} 态）/ 质量 ${data.report.quality}`
            : ''),
      )
      void qc.invalidateQueries({ queryKey: ['tasks'] })
      void qc.invalidateQueries({ queryKey: ['audit'] })
      void qc.invalidateQueries({ queryKey: ['health'] })
      void qc.invalidateQueries({ queryKey: ['daily'] })
      void qc.invalidateQueries({ queryKey: ['syncStatus'] })
    },
    onError: (e) => setMessage(`同步失败：[${e.code}] ${e.message}`),
  })

  const filteredTasks = useMemo(() => {
    const list = tasks.data?.tasks ?? []
    if (taskFilter === 'failed') return list.filter((t) => t.status === 'failed' || t.status === 'partial')
    if (taskFilter === 'success') return list.filter((t) => t.status === 'success')
    return list
  }, [tasks.data, taskFilter])

  const filteredAudit = useMemo(() => {
    const list = audit.data?.events ?? []
    if (auditFilter === 'plan') return list.filter((e) => e.category.includes('plan'))
    if (auditFilter === 'safety') return list.filter((e) => e.category.includes('safety'))
    if (auditFilter === 'tech') return list.filter((e) => !e.category.includes('plan') && !e.category.includes('safety'))
    return list
  }, [audit.data, auditFilter])

  const show = (section: OpsTab) => tab === 'all' || tab === section

  return (
    <Page className="space-y-[var(--hs-gap)]">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[var(--hs-fs-h1)] font-bold tracking-tight" style={{ color: 'var(--hs-ink)' }}>
            运维台
          </h1>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            模型与数据源配置 · 系统健康 · 原始数据覆盖与同步 · 任务与审计日志
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DateNav mode="daily" value={day} onChange={setDay} />
          <button
            onClick={() => sync.mutate(day)}
            disabled={sync.isPending}
            className="hs-btn hs-btn-primary"
          >
            {sync.isPending ? '同步中…' : '同步并生成日报'}
          </button>
        </div>
      </header>

      <div
        className="flex flex-wrap items-center gap-1.5 rounded-[var(--hs-r)] border p-1.5"
        style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}
      >
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setTab(t.key)}
            className={`rounded-[var(--hs-r-sm)] px-3 py-1.5 text-[var(--hs-fs-small)] font-semibold transition ${
              tab === t.key ? 'hs-btn-active' : 'hover:bg-[var(--hs-surface-2)]'
            }`}
            style={tab === t.key ? undefined : { color: 'var(--hs-ink-3)' }}
          >
            {t.label}
          </button>
        ))}
      </div>

      {message && (
        <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2 text-sm hs-text-2">
          {message}
        </div>
      )}

      {show('config') && <SystemConfigSection />}

      {show('health') && (
        <Section id="ops-health" title="系统健康">
          {health.isLoading && <p className="text-sm hs-text-3">检测中…</p>}
          {health.data && (
            <>
              <div className="flex items-center gap-3">
                <span
                  className={`inline-flex h-2.5 w-2.5 rounded-full ${
                    health.data.status === 'ok' ? 'hs-dot-p4' : 'hs-dot-p2'
                  }`}
                />
                <span className="text-sm font-semibold hs-text-1">
                  {health.data.status === 'ok' ? '全部依赖就绪' : '存在降级或未就绪项'} · v{health.data.version} · 规则 {health.data.risk_rule_version}
                </span>
              </div>
              <div className="mt-3 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
                {(health.data.deps ?? []).map((d) => (
                  <div
                    key={d.name}
                    className="flex items-center justify-between gap-2 rounded-lg border hs-bd hs-bg-2 px-3 py-2.5"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium hs-text-1">{d.name}</div>
                      {d.detail && (
                        <div className="truncate text-[11px] hs-text-3" title={d.detail}>
                          {d.detail}
                        </div>
                      )}
                    </div>
                    <span className={`shrink-0 whitespace-nowrap text-xs font-semibold ${d.ok ? 'hs-text-p4' : 'hs-text-p2'}`}>
                      {d.ok ? '正常' : '未就绪'}
                    </span>
                  </div>
                ))}
              </div>
            </>
          )}
        </Section>
      )}

      {show('sync') && (
        <Section id="ops-sync" title="数据同步状态">
          {syncStatus.isLoading && <p className="text-sm hs-text-3">加载中…</p>}
          {syncStatus.error && (
            <p className="text-sm hs-text-p1">[{syncStatus.error.code}] {syncStatus.error.message}</p>
          )}
          {syncStatus.data && (
            <div className="space-y-4 text-sm">
              <div className="grid gap-2.5 sm:grid-cols-3">
                <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                  <div className="hs-label">最近校验</div>
                  <div className="mt-1 text-sm font-semibold hs-text-1">
                    {syncStatus.data.last_verification
                      ? `${syncStatus.data.last_verification.report}（差异 ${
                          syncStatus.data.last_verification.diff ?? '—'
                        }）`
                      : '从未运行'}
                  </div>
                </div>
                <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                  <div className="hs-label">Tredict 活动镜像</div>
                  <div className="mt-1 text-sm font-semibold tabular-nums hs-text-1">
                    {syncStatus.data.tredict_activity_mirror} 条
                  </div>
                </div>
                <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                  <div className="hs-label">同步账本</div>
                  <div className="mt-1 text-sm font-semibold tabular-nums hs-text-1">
                    {syncStatus.data.sync_ledger.rows} 行 · 失败{' '}
                    <span className={syncStatus.data.sync_ledger.failed > 0 ? 'hs-text-p1' : 'hs-text-p4'}>
                      {syncStatus.data.sync_ledger.failed}
                    </span>
                  </div>
                </div>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                {Object.entries(syncStatus.data.datasets ?? {}).map(([name, v]) => {
                  const isFit = name.startsWith('fit')
                  return (
                    <div
                      key={name}
                      className="flex items-center justify-between gap-3 rounded-lg border hs-bd px-3 py-2.5"
                      style={{ background: 'var(--hs-surface-2)' }}
                    >
                      <div className="min-w-0">
                        <div className="truncate text-xs font-semibold hs-text-1" title={name}>
                          {DATASET_LABELS[name] ?? name}
                        </div>
                        <div className="mt-0.5 text-[11px] tabular-nums hs-text-3">
                          最新：{v.latest || '暂无'}
                        </div>
                      </div>
                      <span className="shrink-0 whitespace-nowrap rounded border hs-bd bg-white px-2 py-0.5 text-xs font-semibold tabular-nums hs-text-2">
                        {v.files} {isFit ? '个文件' : '天'}
                      </span>
                    </div>
                  )
                })}
              </div>

              <p className="text-xs hs-text-3">
                校验口径：只有「同一路径的值不同」才算错误；Garmin 新增字段记作 schema 漂移，发现差异时会在消息中心提醒。
              </p>
            </div>
          )}
        </Section>
      )}

      {show('tasks') && (
        <Section
          id="ops-tasks"
          title="任务状态"
          right={
            <div className="flex flex-wrap items-center gap-1">
              {(
                [
                  { k: 'all', l: '全部' },
                  { k: 'failed', l: '异常/失败' },
                  { k: 'success', l: '正常完成' },
                ] as const
              ).map((f) => (
                <button
                  key={f.k}
                  type="button"
                  onClick={() => {
                    setTaskFilter(f.k)
                    setTaskLimit(15)
                  }}
                  className={`hs-btn ${taskFilter === f.k ? 'hs-btn-active' : ''}`}
                >
                  {f.l}
                </button>
              ))}
            </div>
          }
        >
          {filteredTasks.length > 0 ? (
            <div className="space-y-3">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="text-xs hs-text-3">
                    <tr>
                      <th className="py-2 pr-4 whitespace-nowrap">类型</th>
                      <th className="py-2 pr-4 whitespace-nowrap">状态</th>
                      <th className="py-2 pr-4 whitespace-nowrap">开始时间</th>
                      <th className="py-2 pr-4 whitespace-nowrap">尝试</th>
                      <th className="py-2 pr-4 whitespace-nowrap">错误详情</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTasks.slice(0, taskLimit).map((t) => (
                      <tr key={t.id} className="border-t hs-bd">
                        <td className="py-2 pr-4 whitespace-nowrap font-medium hs-text-1">{t.task_type}</td>
                        <td className="py-2 pr-4 whitespace-nowrap">
                          <StatusPill status={t.status} />
                        </td>
                        <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{fmt(t.started_at)}</td>
                        <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{t.attempts}</td>
                        <td className="py-2 pr-4 text-xs hs-text-p1">
                          {t.error ? `[${t.error.code}] ${t.error.message}` : '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {filteredTasks.length > taskLimit && (
                <button
                  type="button"
                  className="hs-btn"
                  onClick={() => setTaskLimit((n) => n + 20)}
                >
                  展开更多（已显示 {Math.min(taskLimit, filteredTasks.length)} / 共 {filteredTasks.length} 条）
                </button>
              )}
            </div>
          ) : (
            <p className="text-sm hs-text-3">暂无匹配的任务记录。点击上方「同步并生成日报」可产生记录。</p>
          )}
        </Section>
      )}

      {show('audit') && (
        <Section
          id="ops-audit"
          title="审计日志"
          right={
            <div className="flex flex-wrap items-center gap-1">
              {(
                [
                  { k: 'all', l: '全部' },
                  { k: 'plan', l: '计划变更' },
                  { k: 'safety', l: '安全拦截' },
                  { k: 'tech', l: '同步与技术' },
                ] as const
              ).map((f) => (
                <button
                  key={f.k}
                  type="button"
                  onClick={() => {
                    setAuditFilter(f.k)
                    setAuditLimit(15)
                  }}
                  className={`hs-btn ${auditFilter === f.k ? 'hs-btn-active' : ''}`}
                >
                  {f.l}
                </button>
              ))}
            </div>
          }
        >
          {filteredAudit.length > 0 ? (
            <div className="space-y-3">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="text-xs hs-text-3">
                    <tr>
                      <th className="py-2 pr-4 whitespace-nowrap">分类</th>
                      <th className="py-2 pr-4 whitespace-nowrap">时间</th>
                      <th className="py-2 pr-4 whitespace-nowrap">关联对象</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredAudit.slice(0, auditLimit).map((e) => (
                      <tr key={e.id} className="border-t hs-bd">
                        <td className="py-2 pr-4 whitespace-nowrap">
                          <span className="rounded hs-bg-2 px-2 py-0.5 text-[11px] font-medium hs-text-2">
                            {AUDIT_CATEGORY_LABEL[e.category] ?? e.category}
                          </span>
                        </td>
                        <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{fmt(e.at)}</td>
                        <td className="py-2 pr-4 text-xs hs-text-2">{e.ref}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {filteredAudit.length > auditLimit && (
                <button
                  type="button"
                  className="hs-btn"
                  onClick={() => setAuditLimit((n) => n + 20)}
                >
                  展开更多（已显示 {Math.min(auditLimit, filteredAudit.length)} / 共 {filteredAudit.length} 条）
                </button>
              )}
            </div>
          ) : (
            <p className="text-sm hs-text-3">暂无匹配的审计记录。</p>
          )}
        </Section>
      )}
    </Page>
  )
}