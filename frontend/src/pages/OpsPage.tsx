import { useMemo, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, ApiError } from '../api/client'
import type { AuditEvent, HealthResponse, SyncStatusResponse, TaskRun } from '../api/types'
import { Page, Section } from '../components/ui/layout'
import { DateNav } from '../components/ui/DateNav'
import { StatusPill } from '../components/ui/badges'
import { SystemConfigSection } from '../components/ops/SystemConfigSection'
import { useActionMutation } from '../hooks/useActionMutation'
import { todayISO } from '../lib/date'

const fmt = (ts?: string | null) => (ts ? new Date(ts).toLocaleString('zh-CN', { hour12: false }) : '—')
const DATASET_LABELS: Record<string, string> = {
  daily_summary: '日汇总 (daily_summary)', sleep: '睡眠 (sleep)', hrv: 'HRV (hrv)', spo2: '血氧 (spo2)',
  respiration: '呼吸 (respiration)', weight: '体重 (weight)', activities: '运动活动 (activities)',
  fit_json: 'FIT 明细 JSON', fit_jsonl: 'FIT 逐秒流 JSONL', environment: '环境天气 (environment)',
}
const AUDIT_CATEGORY_LABEL: Record<string, string> = {
  dataSource: '数据源',
  quality: '数据质量',
  calculation: '计算引擎',
  risk: '安全拦截',
  planVersion: '计划版本',
  upload: '佳明上传',
  task: '任务调度',
  modelChange: '模型变更',
}

type OpsTab = 'all' | 'config' | 'health' | 'sync' | 'tasks' | 'audit'
type TaskFilter = 'all' | 'failed' | 'success'
type AuditFilter = 'all' | 'plan' | 'safety' | 'tech'

const TABS: ReadonlyArray<[OpsTab, string]> = [['all', '全部概览'], ['config', '模型与数据源'], ['health', '系统健康'], ['sync', '数据同步'], ['tasks', '任务记录'], ['audit', '审计日志']]
const TASK_FILTERS: ReadonlyArray<[TaskFilter, string]> = [['all', '全部'], ['failed', '异常/失败'], ['success', '正常完成']]
const AUDIT_FILTERS: ReadonlyArray<[AuditFilter, string]> = [['all', '全部'], ['plan', '计划变更'], ['safety', '安全拦截'], ['tech', '同步与技术']]

interface SyncResponse {
  accepted: boolean; date: string
  sync: { status: string; written: string[]; skipped: string[]; missing: string[]; errors: Record<string, string> }
  report?: { priority: string | null; data_state: string | null; triggered_rules: string[]; quality: string }
}

const FilterButtons = <T extends string>({ items, value, onChange }: { items: ReadonlyArray<readonly [T, string]>; value: T; onChange: (next: T) => void }) => (
  <div className="flex flex-wrap items-center gap-1">
    {items.map(([k, l]) => (
      <button key={k} type="button" onClick={() => onChange(k)} className={`hs-btn ${value === k ? 'hs-btn-active' : ''}`}>{l}</button>
    ))}
  </div>
)

function PagedTable<T>({ headers, rows, limit, onMore, emptyText, renderRow }: { headers: readonly string[]; rows: T[]; limit: number; onMore: () => void; emptyText: string; renderRow: (row: T) => ReactNode }) {
  if (rows.length === 0) return <p className="text-sm hs-text-3">{emptyText}</p>
  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="text-xs hs-text-3"><tr>{headers.map((h) => <th key={h} className="py-2 pr-4 whitespace-nowrap">{h}</th>)}</tr></thead>
          <tbody>{rows.slice(0, limit).map(renderRow)}</tbody>
        </table>
      </div>
      {rows.length > limit && (
        <button type="button" className="hs-btn" onClick={onMore}>展开更多（已显示 {Math.min(limit, rows.length)} / 共 {rows.length} 条）</button>
      )}
    </div>
  )
}

export default function OpsPage() {
  const [day, setDay] = useState(() => todayISO())
  const [message, setMessage] = useState<string | null>(null)
  const [tab, setTab] = useState<OpsTab>('all')
  const [taskFilter, setTaskFilter] = useState<TaskFilter>('all')
  const [taskLimit, setTaskLimit] = useState(15)
  const [auditFilter, setAuditFilter] = useState<AuditFilter>('all')
  const [auditLimit, setAuditLimit] = useState(15)

  const health = useQuery<HealthResponse, ApiError>({ queryKey: ['health'], queryFn: () => api.get('/api/ops/health'), refetchInterval: 15000 })
  const tasks = useQuery<{ tasks: TaskRun[] }, ApiError>({ queryKey: ['tasks'], queryFn: () => api.get('/api/ops/tasks?limit=100') })
  const audit = useQuery<{ events: AuditEvent[] }, ApiError>({ queryKey: ['audit'], queryFn: () => api.get('/api/ops/audit?limit=100') })
  const syncStatus = useQuery<SyncStatusResponse, ApiError>({ queryKey: ['syncStatus'], queryFn: () => api.get('/api/ops/sync-status'), refetchInterval: 30000 })

  const sync = useActionMutation<SyncResponse, string>({
    mutationFn: (d) => api.post('/api/ops/sync', { mode: 'incremental', date: d }),
    setStatus: (m) => setMessage(m), errorPrefix: '同步失败',
    invalidate: [['tasks'], ['audit'], ['health'], ['daily'], ['dailyProposal'], ['environment', 'today'], ['syncStatus'], ['load-series'], ['weekly'], ['monthly']],
    successMsg: (data) =>
      `同步完成（${data.date}）：${data.sync.status}，新写入 ${data.sync.written.length}，跳过 ${data.sync.skipped.length}，缺失 ${data.sync.missing.length}，错误 ${Object.keys(data.sync.errors || {}).length}` +
      (data.report ? ` · 优先级 ${data.report.priority ?? '—'}（${data.report.data_state ?? '—'} 态）/ 质量 ${data.report.quality}` : ''),
  })

  const filteredTasks = useMemo(() => {
    const list = tasks.data?.tasks ?? []
    return taskFilter === 'failed' ? list.filter((t) => t.status === 'failed' || t.status === 'partial') : taskFilter === 'success' ? list.filter((t) => t.status === 'success') : list
  }, [tasks.data, taskFilter])

  const filteredAudit = useMemo(() => {
    const list = audit.data?.events ?? []
    if (auditFilter === 'plan') return list.filter((e) => e.category === 'planVersion' || e.category.includes('plan'))
    if (auditFilter === 'safety') return list.filter((e) => e.category === 'risk' || e.category.includes('safety'))
    if (auditFilter === 'tech') {
      return list.filter(
        (e) =>
          e.category !== 'risk' &&
          e.category !== 'planVersion' &&
          !e.category.includes('plan') &&
          !e.category.includes('safety'),
      )
    }
    return list
  }, [audit.data, auditFilter])

  const show = (section: OpsTab) => tab === 'all' || tab === section

  return (
    <Page className="space-y-[var(--hs-gap)]">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[var(--hs-fs-h1)] font-bold tracking-tight" style={{ color: 'var(--hs-ink)' }}>运维台</h1>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>模型与数据源配置 · 系统健康 · 原始数据覆盖与同步 · 任务与审计日志</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DateNav mode="daily" value={day} onChange={setDay} />
          <button onClick={() => sync.mutate(day)} disabled={sync.isPending} className="hs-btn hs-btn-primary">
            {sync.isPending ? '同步中…' : '同步并生成日报'}
          </button>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-1.5 rounded-[var(--hs-r)] border p-1.5" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}>
        {TABS.map(([k, label]) => (
          <button key={k} type="button" onClick={() => setTab(k)} className={`rounded-[var(--hs-r-sm)] px-3 py-1.5 text-[var(--hs-fs-small)] font-semibold transition ${tab === k ? 'hs-btn-active' : 'hover:bg-[var(--hs-surface-2)]'}`} style={tab === k ? undefined : { color: 'var(--hs-ink-3)' }}>
            {label}
          </button>
        ))}
      </div>

      {message && <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2 text-sm hs-text-2">{message}</div>}
      {show('config') && <SystemConfigSection />}

      {show('health') && (
        <Section id="ops-health" title="系统健康">
          {health.isLoading && <p className="text-sm hs-text-3">检测中…</p>}
          {health.data && (
            <>
              <div className="flex items-center gap-3">
                <span className={`inline-flex h-2.5 w-2.5 rounded-full ${health.data.status === 'ok' ? 'hs-dot-p4' : 'hs-dot-p2'}`} />
                <span className="text-sm font-semibold hs-text-1">
                  {health.data.status === 'ok' ? '全部依赖就绪' : '存在降级或未就绪项'} · v{health.data.version} · 规则 {health.data.risk_rule_version}
                </span>
              </div>
              <div className="mt-3 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
                {(health.data.deps ?? []).map((d) => (
                  <div key={d.name} className="flex items-center justify-between gap-2 rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium hs-text-1">{d.name}</div>
                      {d.detail && <div className="truncate text-[11px] hs-text-3" title={d.detail}>{d.detail}</div>}
                    </div>
                    <span className={`shrink-0 whitespace-nowrap text-xs font-semibold ${d.ok ? 'hs-text-p4' : 'hs-text-p2'}`}>{d.ok ? '正常' : '未就绪'}</span>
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
          {syncStatus.error && <p className="text-sm hs-text-p1">[{syncStatus.error.code}] {syncStatus.error.message}</p>}
          {syncStatus.data && (
            <div className="space-y-4 text-sm">
              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                  <div className="hs-label">最近校验</div>
                  <div className="mt-1 text-sm font-semibold hs-text-1">
                    {syncStatus.data.last_verification ? `${syncStatus.data.last_verification.report}（差异 ${syncStatus.data.last_verification.diff ?? '—'}）` : '从未运行'}
                  </div>
                </div>
                <div className="rounded-lg border hs-bd hs-bg-2 px-3 py-2.5">
                  <div className="hs-label">同步账本</div>
                  <div className="mt-1 text-sm font-semibold tabular-nums hs-text-1">
                    {syncStatus.data.sync_ledger.rows} 行 · 失败 <span className={syncStatus.data.sync_ledger.failed > 0 ? 'hs-text-p1' : 'hs-text-p4'}>{syncStatus.data.sync_ledger.failed}</span>
                  </div>
                </div>
              </div>
              <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                {Object.entries(syncStatus.data.datasets ?? {}).map(([name, v]) => (
                  <div key={name} className="flex items-center justify-between gap-3 rounded-lg border hs-bd px-3 py-2.5" style={{ background: 'var(--hs-surface-2)' }}>
                    <div className="min-w-0">
                      <div className="truncate text-xs font-semibold hs-text-1" title={name}>{DATASET_LABELS[name] ?? name}</div>
                      <div className="mt-0.5 text-[11px] tabular-nums hs-text-3">最新：{v.latest || '暂无'}</div>
                    </div>
                    <span className="shrink-0 whitespace-nowrap rounded border hs-bd bg-white px-2 py-0.5 text-xs font-semibold tabular-nums hs-text-2">
                      {v.files} {name.startsWith('fit') ? '个文件' : '天'}
                    </span>
                  </div>
                ))}
              </div>
              <p className="text-xs hs-text-3">校验口径：只有「同一路径的值不同」才算错误；Garmin 新增字段记作 schema 漂移，发现差异时会在消息中心提醒。</p>
            </div>
          )}
        </Section>
      )}

      {show('tasks') && (
        <Section id="ops-tasks" title="任务状态" right={<FilterButtons items={TASK_FILTERS} value={taskFilter} onChange={(k) => { setTaskFilter(k); setTaskLimit(15) }} />}>
          <PagedTable
            headers={['类型', '状态', '开始时间', '尝试', '错误详情']}
            rows={filteredTasks}
            limit={taskLimit}
            onMore={() => setTaskLimit((n) => n + 20)}
            emptyText="暂无匹配的任务记录。点击上方「同步并生成日报」可产生记录。"
            renderRow={(t) => (
              <tr key={t.id} className="border-t hs-bd">
                <td className="py-2 pr-4 whitespace-nowrap font-medium hs-text-1">{t.task_type}</td>
                <td className="py-2 pr-4 whitespace-nowrap"><StatusPill status={t.status} /></td>
                <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{fmt(t.started_at)}</td>
                <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{t.attempts}</td>
                <td className="py-2 pr-4 text-xs hs-text-p1">{t.error ? `[${t.error.code}] ${t.error.message}` : '—'}</td>
              </tr>
            )}
          />
        </Section>
      )}

      {show('audit') && (
        <Section id="ops-audit" title="审计日志" right={<FilterButtons items={AUDIT_FILTERS} value={auditFilter} onChange={(k) => { setAuditFilter(k); setAuditLimit(15) }} />}>
          <PagedTable
            headers={['分类', '时间', '关联对象']}
            rows={filteredAudit}
            limit={auditLimit}
            onMore={() => setAuditLimit((n) => n + 20)}
            emptyText="暂无匹配的审计记录。"
            renderRow={(e) => (
              <tr key={e.id} className="border-t hs-bd">
                <td className="py-2 pr-4 whitespace-nowrap">
                  <span className="rounded hs-bg-2 px-2 py-0.5 text-[11px] font-medium hs-text-2">{AUDIT_CATEGORY_LABEL[e.category] ?? e.category}</span>
                </td>
                <td className="py-2 pr-4 whitespace-nowrap tabular-nums hs-text-3">{fmt(e.at)}</td>
                <td className="py-2 pr-4 text-xs hs-text-2">{e.ref}</td>
              </tr>
            )}
          />
        </Section>
      )}
    </Page>
  )
}
