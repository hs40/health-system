/** 全局外壳：6 项主导航 + 右上角三个工具入口（环境数据抽屉 / 消息中心抽屉 / 运维台路由），共 8 个页面路由。 */
import { Suspense, lazy, useState } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from './api/client'
import type { EnvironmentResponse } from './api/types'
import { Drawer } from './components/ui/Drawer'
import { Chip, StatusDot } from './components/ui/badges'
import { useActionMutation } from './hooks/useActionMutation'
import { todayISO } from './lib/date'

const DailyPage = lazy(() => import('./pages/reports/DailyPage'))
const WeeklyPage = lazy(() => import('./pages/reports/WeeklyPage'))
const MonthlyPage = lazy(() => import('./pages/reports/MonthlyPage'))
const Plan12wPage = lazy(() => import('./pages/Plan12wPage'))
const OpsPage = lazy(() => import('./pages/OpsPage'))
const DataPage = lazy(() => import('./pages/DataPage'))
const TrainingPage = lazy(() => import('./pages/training/TrainingPage'))
const TrainingDetailPage = lazy(() => import('./pages/training/TrainingDetailPage'))

const NAV = [
  { to: '/daily', label: '日报' }, { to: '/weekly', label: '周报' }, { to: '/monthly', label: '月报' },
  { to: '/plan12w', label: '12 周计划' }, { to: '/data', label: '数据趋势' }, { to: '/training', label: '运动训练' },
]
const LEGACY_REDIRECTS = ['/strategy', '/strategy-compare', '/messages', '/environment', '*']
const navStyle = ({ isActive }: { isActive: boolean }) => ({ color: isActive ? '#fff' : 'var(--hs-ink-3)', background: isActive ? 'var(--hs-accent)' : undefined })
const navCls = (extra: string) => ({ isActive }: { isActive: boolean }) =>
  `${extra} rounded-[var(--hs-r-sm)] px-2.5 py-1.5 text-[var(--hs-fs-small)] font-semibold transition ${isActive ? '' : 'hover:bg-[var(--hs-surface-2)]'}`

const useTodayEnv = (staleTime?: number) => {
  const today = todayISO()
  return useQuery<EnvironmentResponse>({
    queryKey: ['environment', 'today', today],
    queryFn: () => api.get(`/api/environment/daily?date=${today}`),
    retry: false,
    staleTime,
  })
}

export default function App() {
  const [drawer, setDrawer] = useState<'env' | 'messages' | null>(null)
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()

  const currentNavLabel =
    NAV.find((n) => location.pathname === n.to || location.pathname.startsWith(`${n.to}/`))?.label ??
    (location.pathname.startsWith('/ops') ? '运维台' : '导航')

  const openLink = (link: string) => {
    if (!link) return
    setDrawer(null); setMobileMenuOpen(false); navigate(link)
  }

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-30 border-b backdrop-blur" style={{ borderColor: 'var(--hs-border)', background: 'rgba(255,255,255,.92)' }}>
        <div className="mx-auto flex items-center gap-3 px-4 sm:px-6" style={{ maxWidth: 'var(--hs-content-max)', height: 56 }}>
          <span className="shrink-0 text-[15px] font-bold tracking-tight" style={{ color: 'var(--hs-ink)' }}>健康运动</span>
          <button type="button" className="hs-btn lg:hidden" aria-label="打开导航菜单" aria-expanded={mobileMenuOpen} onClick={() => setMobileMenuOpen((v) => !v)}>
            <span aria-hidden>☰</span><span>{currentNavLabel}</span>
          </button>
          <nav className="hidden flex-1 items-center gap-0.5 whitespace-nowrap lg:flex">
            {NAV.map((n) => <NavLink key={n.to} to={n.to} className={navCls('shrink-0 whitespace-nowrap')} style={navStyle}>{n.label}</NavLink>)}
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <EnvToolButton onClick={() => setDrawer('env')} />
            <ToolButton label="消息" icon="✉" onClick={() => setDrawer('messages')} badge />
            <NavLink to="/ops" className={navCls('flex items-center gap-1')} style={navStyle} title="运维台" aria-label="运维台">
              <span aria-hidden className="text-[13px]">⚙</span><span className="hidden sm:inline">运维</span>
            </NavLink>
          </div>
        </div>

        {mobileMenuOpen && (
          <div className="border-t px-4 py-3 lg:hidden" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
              {[...NAV, { to: '/ops', label: '⚙ 运维台' }].map((n) => (
                <NavLink
                  key={n.to}
                  to={n.to}
                  onClick={() => setMobileMenuOpen(false)}
                  className="rounded-[var(--hs-r-sm)] border px-2.5 py-2 text-center text-[var(--hs-fs-small)] font-semibold transition"
                  style={({ isActive }) => ({
                    borderColor: isActive ? 'var(--hs-accent)' : 'var(--hs-border)',
                    color: isActive ? '#fff' : 'var(--hs-ink-2)',
                    background: isActive ? 'var(--hs-accent)' : 'var(--hs-surface-2)',
                  })}
                >
                  {n.label}
                </NavLink>
              ))}
            </div>
          </div>
        )}
      </header>

      <main className="py-[var(--hs-gap)]">
        <Suspense fallback={<div className="hs-card mx-auto mt-6 max-w-md">加载中…</div>}>
          <Routes>
            <Route path="/" element={<Navigate to="/daily" replace />} />
            <Route path="/daily" element={<DailyPage />} />
            <Route path="/reports/daily" element={<DailyPage />} />
            <Route path="/plan" element={<Navigate to="/plan12w" replace />} />
            <Route path="/weekly" element={<WeeklyPage />} />
            <Route path="/monthly" element={<MonthlyPage />} />
            <Route path="/plan12w" element={<Plan12wPage />} />
            <Route path="/data" element={<DataPage />} />
            <Route path="/load" element={<Navigate to="/training#load" replace />} />
            <Route path="/training" element={<TrainingPage />} />
            <Route path="/training/detail" element={<TrainingDetailPage />} />
            <Route path="/ops" element={<OpsPage />} />
            {LEGACY_REDIRECTS.map((p) => <Route key={p} path={p} element={<Navigate to="/daily" replace />} />)}
          </Routes>
        </Suspense>
      </main>

      <Drawer open={drawer === 'env'} title="环境数据" subtitle="雨雪或低于 5℃ 时强制室内（硬性约束，不可被策略覆盖）" onClose={() => setDrawer(null)}>
        <EnvDrawerBody />
      </Drawer>
      <Drawer open={drawer === 'messages'} title="消息中心" subtitle="已读 ≠ 已解决；标记已读不会改变任何计划状态" onClose={() => setDrawer(null)}>
        <MessagesDrawerBody onOpenLink={openLink} />
      </Drawer>
    </div>
  )
}

function EnvToolButton({ onClick }: { onClick: () => void }) {
  const d = useTodayEnv(10 * 60_000).data
  const severe = Boolean(d && (d.is_rain || d.is_snow || (d.temp_c != null && d.temp_c < 5)))
  const summary = d?.available && d.temp_c != null ? `${Math.round(d.temp_c)}℃ · ${severe ? '宜室内' : '可户外'}` : '环境'
  return (
    <button onClick={onClick} className="flex items-center gap-1 rounded-[var(--hs-r-sm)] px-2.5 py-1.5 text-[var(--hs-fs-small)] font-semibold transition hover:bg-[var(--hs-surface-2)]" style={{ color: severe ? 'var(--hs-p1)' : 'var(--hs-ink-3)' }} title="查看今日训练环境" aria-label="环境">
      <span aria-hidden className="text-[13px]">◎</span><span className="hidden sm:inline tabular-nums">{summary}</span>
    </button>
  )
}

function ToolButton({ label, icon, onClick, badge }: { label: string; icon: string; onClick: () => void; badge?: boolean }) {
  const messages = useQuery<{ items: MsgItem[]; unread_count: number }>({
    queryKey: ['messages'], queryFn: () => api.get('/api/messages'), retry: false, enabled: Boolean(badge), staleTime: 60_000,
  })
  const unread = messages.data?.unread_count ?? 0
  return (
    <button onClick={onClick} className="relative flex items-center gap-1 rounded-[var(--hs-r-sm)] px-2 py-1.5 text-[var(--hs-fs-small)] font-semibold transition hover:bg-[var(--hs-surface-2)]" style={{ color: 'var(--hs-ink-3)' }} title={label} aria-label={label}>
      <span aria-hidden className="text-[13px]">{icon}</span><span className="hidden sm:inline">{label}</span>
      {badge && unread > 0 && (
        <span className="absolute -right-0.5 top-0.5 flex h-3.5 min-w-3.5 items-center justify-center rounded-full px-1 text-[9px] font-bold text-white" style={{ background: 'var(--hs-p1)' }}>
          {unread > 99 ? '99+' : unread}
        </span>
      )}
    </button>
  )
}

function EnvDrawerBody() {
  const env = useTodayEnv()
  const d = env.data
  if (env.isLoading) return <div className="hs-skeleton h-24" />
  if (!d) return <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>今日环境数据不可用。系统不会因数据缺失而放宽任何安全阈值。</p>
  const severe = d.is_rain || d.is_snow || (d.temp_c != null && d.temp_c < 5)
  const rows: [string, string][] = [
    ['天气', d.weather_text || '—'], ['气温', d.temp_c != null ? `${d.temp_c} ℃` : '数据缺失'],
    ['降水', d.precip_mm != null ? `${d.precip_mm} mm` : '—'], ['湿度', d.humidity != null ? `${d.humidity}%` : '—'],
    ['风力', d.wind_scale ?? '—'], ['地点', d.location_name || '—'],
  ]
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        {d.available ? (
          <Chip tone={severe ? 'p1' : 'p4'}><StatusDot tone={severe ? 'p1' : 'p4'} />{severe ? '硬性约束：强制室内' : '可户外训练'}</Chip>
        ) : (
          <Chip tone="p2">数据不可用</Chip>
        )}
      </div>
      <dl className="grid grid-cols-[5rem_1fr] gap-y-1.5 text-[var(--hs-fs-small)]">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt style={{ color: 'var(--hs-ink-4)' }}>{k}</dt>
            <dd className="font-semibold" style={{ color: 'var(--hs-ink)' }}>{v}</dd>
          </div>
        ))}
      </dl>
      <p className="text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-4)' }}>
        来源：{d.source} · 采集 {d.fetched_at?.slice(0, 16).replace('T', ' ') ?? '—'}。雨雪或低于 5℃ 会强制改为室内训练，该约束优先级高于季节策略。
      </p>
    </div>
  )
}

interface MsgItem { message_id: string; at: string; importance: string; title: string; body: string; link: string; is_read: boolean; is_resolved: boolean }

function MessagesDrawerBody({ onOpenLink }: { onOpenLink: (link: string) => void }) {
  const [err, setErr] = useState<string | null>(null)
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({})
  const list = useQuery<{ items: MsgItem[]; unread_count: number }>({ queryKey: ['messages'], queryFn: () => api.get('/api/messages'), retry: false, staleTime: 60_000 })
  const markGroup = useActionMutation<unknown, { key: string; ids: string[] }>({
    mutationFn: ({ ids }) => Promise.all(ids.map((id) => api.post(`/api/messages/${id}/read`))),
    invalidate: [['messages']],
    onError: (e) => setErr(e.message),
  })
  const markAll = useActionMutation<{ updated: number }>({ mutationFn: () => api.post('/api/messages/read-all'), invalidate: [['messages']], onError: (e) => setErr(e.message) })

  const items = list.data?.items ?? []
  const unread = list.data?.unread_count ?? 0
  const busy = markGroup.isPending || markAll.isPending
  const groupMap = new Map<string, { key: string; head: MsgItem; all: MsgItem[] }>()
  for (const m of items.slice(0, 60)) {
    const key = `${m.importance}::${m.title}`
    const hit = groupMap.get(key)
    if (hit) hit.all.push(m); else groupMap.set(key, { key, head: m, all: [m] })
  }

  if (list.isLoading) return <div className="hs-skeleton h-24" />
  if (items.length === 0) return <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>暂无消息。</p>

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
          共 {items.length} 条 · 未读 {unread} 条{items.length > 60 ? '（仅展示最近 60 条）' : ''}
        </span>
        <button className="hs-btn" aria-label="全部标记已读" onClick={() => { setErr(null); markAll.mutate() }} disabled={busy || unread === 0}>
          {markAll.isPending ? '处理中…' : '全部标记已读'}
        </button>
      </div>
      {err && <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p1)' }}>操作失败：{err}</p>}
      <ul className="space-y-2">
        {Array.from(groupMap.values()).map((g) => {
          const m = g.head
          const anyUnread = g.all.some((x) => !x.is_read)
          const expanded = Boolean(expandedGroups[g.key])
          return (
            <li key={g.key} className="rounded-[var(--hs-r-sm)] border p-2.5" style={{ borderColor: 'var(--hs-border)', background: !anyUnread ? 'var(--hs-surface)' : 'var(--hs-accent-soft)' }}>
              <div className="flex flex-wrap items-center gap-1.5">
                <Chip tone={m.importance === 'high' ? 'p1' : 'neutral'}>{m.importance === 'high' ? '重要' : '普通'}</Chip>
                <span className="text-[var(--hs-fs-small)] font-bold" style={{ color: 'var(--hs-ink)' }}>{m.title}</span>
                {g.all.length > 1 && <Chip tone="p2">×{g.all.length}</Chip>}
                {anyUnread && <Chip tone="accent">未读</Chip>}
                {m.is_resolved && <Chip tone="p4">已解决</Chip>}
              </div>
              <p className="mt-1 text-[var(--hs-fs-micro)] leading-snug" style={{ color: 'var(--hs-ink-3)' }}>{m.body}</p>
              {expanded && g.all.length > 1 && (
                <ul className="mt-2 space-y-1 border-t pt-1.5" style={{ borderColor: 'var(--hs-border)' }}>
                  {g.all.slice(1).map((sub) => (
                    <li key={sub.message_id} className="flex items-center justify-between gap-2 text-[11px]" style={{ color: 'var(--hs-ink-4)' }}>
                      <span className="tabular-nums">{sub.at?.slice(0, 16).replace('T', ' ')}</span>
                      <span className="truncate">{sub.body}</span>
                    </li>
                  ))}
                </ul>
              )}
              <div className="mt-1.5 flex items-center justify-between gap-2">
                <span className="text-[10px] tabular-nums" style={{ color: 'var(--hs-ink-4)' }}>{m.at?.slice(0, 16).replace('T', ' ')}</span>
                <div className="flex items-center gap-3">
                  {g.all.length > 1 && (
                    <button type="button" className="text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-3)' }} onClick={() => setExpandedGroups((prev) => ({ ...prev, [g.key]: !prev[g.key] }))}>
                      {expanded ? '收起重复' : `其余 ${g.all.length - 1} 次`}
                    </button>
                  )}
                  {m.link && (
                    <button className="text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-3)' }} aria-label={`查看详情：${m.title}`} onClick={() => onOpenLink(m.link)}>查看详情</button>
                  )}
                  {anyUnread && (
                    <button
                      className="text-[var(--hs-fs-micro)] font-semibold"
                      style={{ color: 'var(--hs-accent-ink)' }}
                      aria-label={`标记已读：${m.title}`}
                      onClick={() => {
                        setErr(null)
                        const unreadIds = g.all.filter((x) => !x.is_read).map((x) => x.message_id)
                        markGroup.mutate({ key: g.key, ids: unreadIds })
                      }}
                      disabled={busy}
                    >
                      {markGroup.isPending && markGroup.variables?.key === g.key ? '处理中…' : '标记已读'}
                    </button>
                  )}
                </div>
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
