/** 运动训练月历页：URL query（ym/type/view）驱动状态。 */
import { useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { AthleteProfileResponse } from '../../api/types'
import { fmtDurationClock, WEEKDAYS, todayISO } from '../../lib/date'
import { useTrainingCalendar } from '../../hooks/trainingQueries'
import type { CalendarDay, CalendarItem } from '../../api/training'
import { Chip } from '../../components/ui/badges'
import { Metric, Section } from '../../components/ui/layout'
import { SportIcon } from '../../components/ui/SportIcon'
import { TrainingLoadSection } from '../LoadPage'

const MUSCLE_17_META: ReadonlyArray<[string, string, number?]> = [
  ['CHEST', '胸大肌', 10], ['LATS', '背阔肌', 10], ['QUADS', '股四头肌', 10], ['GLUTES', '臀肌', 8],
  ['HAMSTRINGS', '腘绳肌', 6], ['SHOULDERS', '三角肌', 8], ['TRICEPS', '肱三头肌', 6], ['BICEPS', '肱二头肌', 6],
  ['TRAPS', '斜方肌'], ['LOWER_BACK', '下背部'], ['ABS', '腹直肌'], ['OBLIQUES', '腹斜肌'],
  ['FOREARM', '前臂肌'], ['HIPS', '髋屈肌'], ['ABDUCTORS', '髋外展肌'], ['ADDUCTORS', '髋内收肌'], ['CALVES', '小腿肌'],
]

const EXERCISE_NAME_ZH: Record<string, string> = {
  'BENCH_PRESS/DUMBBELL_BENCH_PRESS': '哑铃卧推', 'BENCH_PRESS/DUMBBELL_FLOOR_PRESS': '哑铃地板卧推', 'BENCH_PRESS/BARBELL_FLOOR_PRESS': '杠铃地板卧推',
  'SQUAT/WEIGHTED_SQUAT': '负重深蹲', 'SQUAT/GOBLET_SQUAT': '高脚杯深蹲', 'SQUAT/DUMBBELL_SQUAT': '哑铃深蹲', 'SQUAT/SUMO_SQUAT': '相扑深蹲',
  'DEADLIFT/ROMANIAN_DEADLIFT': '罗马尼亚硬拉', 'DEADLIFT/DUMBBELL_ROMANIAN_DEADLIFT': '哑铃罗马尼亚硬拉', 'DEADLIFT/DUMBBELL_DEADLIFT': '哑铃硬拉',
  'DEADLIFT/BARBELL_DEADLIFT': '杠铃硬拉', 'DEADLIFT/ONE_ARM_ONE_LEG_DEADLIFT': '单臂单腿硬拉',
  'ROW/DUMBBELL_ROW': '哑铃划船', 'ROW/BENT_OVER_ROW_WITH_DUMBELL': '俯身哑铃划船', 'ROW/INVERTED_ROW': '反向划船',
  'SHOULDER_PRESS/OVERHEAD_DUMBBELL_PRESS': '哑铃过顶推举', 'LUNGE/OVERHEAD_BULGARIAN_SPLIT_SQUAT': '过顶保加利亚分腿蹲',
  'LUNGE/SIDE_LUNGE': '侧弓步', 'LUNGE/LUNGE': '弓箭步', 'PUSH_UP/PUSH_UP': '俯卧撑', 'PUSH_UP/DIAMOND_PUSH_UP': '钻石俯卧撑', 'HIP_RAISE/BARBELL_HIP_THRUST_ON_FLOOR': '杠铃臀推',
}

interface E1rmEntry { date: string; e1rm_kg: number; allometric_score?: number | null; source_weight_kg?: number | null; source_reps?: number | null }

const formatExerciseName = (key: string) => EXERCISE_NAME_ZH[key] ?? (key.split('/')[1] || key.split('/')[0] || key).replace(/_/g, ' ')
const WEEK_HEAD = WEEKDAYS.map((w) => w.replace('周', ''))
const currentYm = () => todayISO().slice(0, 7)
const shiftYm = (ym: string, delta: number) => {
  const [y, m] = ym.split('-').map(Number)
  const d = new Date(y, (m ?? 1) - 1 + delta, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}
const pillText = (item: CalendarItem) => {
  const dist = item.distance_km != null && item.distance_km > 0 ? `${item.distance_km.toFixed(1)}km` : ''
  const rawName = (item.name || item.label || '').trim()
  const title = dist || (rawName.length > 7 ? `${rawName.slice(0, 7)}…` : rawName)
  const minText = item.duration_sec && item.duration_sec > 0 ? `${Math.max(1, Math.round(item.duration_sec / 60))}′` : ''
  return minText ? `${title} · ${minText}` : title
}

export default function TrainingPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const location = useLocation()
  const ym = params.get('ym') ?? currentYm()
  const type = params.get('type') ?? 'all'
  const view = params.get('view') === 'list' ? 'list' : 'calendar'
  const [strengthOpen, setStrengthOpen] = useState(true)

  useEffect(() => {
    if (location.hash === '#load') document.getElementById('load')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [location.hash])

  const { data, isLoading, isError } = useTrainingCalendar(ym, type)
  const capability = useQuery<AthleteProfileResponse, ApiError>({ queryKey: ['coachCapability'], queryFn: () => api.get('/api/coach/capability'), retry: false })
  const today = todayISO()

  const setParam = (next: Record<string, string>) => {
    const p = new URLSearchParams(params)
    Object.entries(next).forEach(([k, v]) => p.set(k, v))
    setParams(p)
  }
  const goDetail = (date: string, seq: number) => navigate(`/training/detail?${new URLSearchParams({ date, seq: String(seq), ym, type }).toString()}`)

  const cells = useMemo<(CalendarDay | null)[]>(() => {
    if (!data) return []
    const [y, m] = ym.split('-').map(Number)
    const lead = (new Date(y, (m ?? 1) - 1, 1).getDay() + 6) % 7
    return [...Array.from({ length: lead }, () => null), ...(data.days ?? [])]
  }, [data, ym])

  const monthStats = useMemo(() => {
    const allItems: { date: string; item: CalendarItem }[] = []
    let totalSec = 0, runKm = 0, strengthCount = 0
    for (const d of data?.days ?? []) {
      for (const item of d.items ?? []) {
        allItems.push({ date: d.date, item })
        totalSec += item.duration_sec ?? 0
        if (item.type === 'running' && item.distance_km) runKm += item.distance_km
        if (item.type === 'strength_training' || item.template === 'strength') strengthCount += 1
      }
    }
    return { totalCount: allItems.length, totalHours: totalSec / 3600, runKm, strengthCount, list: allItems.reverse() }
  }, [data])

  const [year, month] = ym.split('-').map(Number)
  const loadV3 = ((capability.data?.metrics_summary ?? {})['load_v3'] ?? {}) as Record<string, unknown>
  const e1rmLatest = (loadV3['e1rm_latest'] ?? {}) as Record<string, E1rmEntry>
  const muscleSets8w = (loadV3['muscle_weekly_sets_8w'] ?? {}) as Record<string, number>
  const e1rmList = useMemo(() => Object.entries(e1rmLatest).sort(([, a], [, b]) => (b.e1rm_kg ?? 0) - (a.e1rm_kg ?? 0)), [e1rmLatest])
  const muscleRows = useMemo(() => MUSCLE_17_META.map(([code, label, floor]) => ({ code, label, floor, sets: Number(muscleSets8w[code] ?? 0) })), [muscleSets8w])
  const maxMuscleSets = useMemo(() => Math.max(12, ...muscleRows.map((m) => m.sets)), [muscleRows])

  return (
    <div className="mx-auto space-y-[var(--hs-gap)] px-4 sm:px-6" style={{ maxWidth: 'var(--hs-content-max)' }}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>运动训练</h1>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>按 Garmin 实际训练日期查看历史训练；点击单次训练进入心率、配速分段与肌群详情。</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <a href="#load" className="hs-btn">↓ 训练负荷</a>
          <div className="flex items-center gap-1 rounded-[var(--hs-r-sm)] border p-1" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}>
            {([['calendar', '月历视图'], ['list', '列表视图']] as const).map(([v, label]) => (
              <button key={v} type="button" className={`hs-btn ${view === v ? 'hs-btn-active' : 'border-transparent'}`} onClick={() => setParam({ view: v })}>{label}</button>
            ))}
          </div>
        </div>
      </div>

      {data && (
        <div className="grid grid-cols-2 gap-[var(--hs-gap-sm)] sm:grid-cols-4">
          <Metric label="本月训练次数" value={monthStats.totalCount} unit="次" size="md" />
          <Metric label="累计运动时长" value={monthStats.totalHours.toFixed(1)} unit="小时" size="md" />
          <Metric label="累计跑步距离" value={monthStats.runKm.toFixed(1)} unit="km" size="md" />
          <Metric label="力量训练" value={monthStats.strengthCount} unit="次" size="md" />
        </div>
      )}

      {capability.data && (
        <Section
          title="力量 e1RM 与近 8 周 17 肌群有效硬组数"
          hint="v4.2 复合动作修正 e1RM（r_eff ≤ 10 · 含体重 0.67 次方缩放力量）与 17 肌群周均有效刺激容量"
          right={<button type="button" className="hs-btn" onClick={() => setStrengthOpen((v) => !v)}>{strengthOpen ? '收起明细 ▴' : '展开明细 ▾'}</button>}
        >
          {strengthOpen && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>复合力量修正 e1RM 档案</span>
                  <Chip tone="accent">共 {e1rmList.length} 项复合动作</Chip>
                </div>
                {e1rmList.length === 0 ? (
                  <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>暂无满足 r_eff ≤ 10 门控的复合力量 e1RM 记录。</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-[var(--hs-fs-small)]">
                      <thead>
                        <tr style={{ color: 'var(--hs-ink-4)', borderBottom: '1px solid var(--hs-border)' }}>
                          {['复合动作', '修正 e1RM', '体重缩放力', '实测来源'].map((h) => <th key={h} className="py-1.5 pr-2 font-semibold">{h}</th>)}
                          <th className="py-1.5 text-right font-semibold">日期</th>
                        </tr>
                      </thead>
                      <tbody>
                        {e1rmList.slice(0, 8).map(([key, row]) => (
                          <tr key={key} className="border-b" style={{ borderColor: 'var(--hs-border)' }}>
                            <td className="py-1.5 pr-2 font-semibold" style={{ color: 'var(--hs-ink)' }}>{formatExerciseName(key)}</td>
                            <td className="py-1.5 pr-2 font-bold tabular-nums" style={{ color: 'var(--hs-accent-ink)' }}>{row.e1rm_kg.toFixed(1)} kg</td>
                            <td className="py-1.5 pr-2 tabular-nums" style={{ color: 'var(--hs-ink-2)' }}>{row.allometric_score != null ? row.allometric_score.toFixed(2) : '—'}</td>
                            <td className="py-1.5 pr-2 text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                              {row.source_weight_kg != null ? `${row.source_weight_kg}kg` : '—'}{row.source_reps != null ? ` × ${row.source_reps}` : ''}
                            </td>
                            <td className="py-1.5 text-right text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-4)' }}>{row.date.slice(5)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>近 8 周 17 肌群周均有效硬组数</span>
                  <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>橙标提示低于增肌推荐下限</span>
                </div>
                <div className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
                  {muscleRows.map((m) => {
                    const low = m.floor != null && m.sets < m.floor
                    const pct = Math.min(100, Math.round((m.sets / maxMuscleSets) * 100))
                    return (
                      <div key={m.code} className="space-y-1">
                        <div className="flex items-baseline justify-between text-[var(--hs-fs-micro)]">
                          <span className="font-medium" style={{ color: 'var(--hs-ink-2)' }}>{m.label}</span>
                          <span className="font-bold tabular-nums" style={{ color: low ? 'var(--hs-p2)' : 'var(--hs-ink)' }}>{m.sets.toFixed(1)} 组</span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full" style={{ background: 'var(--hs-surface-2)' }}>
                          <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, background: low ? 'var(--hs-p2)' : 'var(--hs-accent)' }} />
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            </div>
          )}
        </Section>
      )}

      <div className="hs-card space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="hs-btn" onClick={() => setParam({ ym: data?.prev_ym ?? shiftYm(ym, -1) })} aria-label="上一个月">← 上月</button>
          <button type="button" className="hs-btn" onClick={() => setParam({ ym: data?.next_ym ?? shiftYm(ym, 1) })} aria-label="下一个月">下月 →</button>
          <button type="button" className="hs-btn" onClick={() => setParam({ ym: currentYm() })}>今天</button>
          <input type="month" className="hs-input" value={ym} onChange={(e) => e.target.value && setParam({ ym: e.target.value })} aria-label="选择年月" />
          <span className="text-[var(--hs-fs-small)] font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>{year} 年 {month} 月</span>
          <div className="ml-auto flex items-center gap-2">
            <label className="hs-label" htmlFor="training-type-filter">运动类型</label>
            <select id="training-type-filter" className="hs-input" value={type} onChange={(e) => setParam({ type: e.target.value })}>
              <option value="all">全部运动类型</option>
              {data?.types?.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
            </select>
          </div>
        </div>

        {isError && <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>日历数据不可用，请稍后重试。</p>}
        {isLoading && <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>加载中…</p>}

        {view === 'calendar' ? (
          <div className="grid grid-cols-7 gap-1.5">
            {WEEK_HEAD.map((w) => <div key={w} className="hs-label py-1 text-center">{w}</div>)}
            {cells.map((day, i) => {
              if (!day) return <div key={`e${i}`} />
              const items = day.items ?? []
              const future = day.date > today
              const clickable = !future && items.length > 0
              return (
                <div
                  key={day.date}
                  className="min-h-[88px] rounded-[var(--hs-r-sm)] border p-1.5"
                  style={{ borderColor: day.date === today ? 'var(--hs-accent)' : 'var(--hs-border)', background: clickable ? 'var(--hs-surface)' : 'var(--hs-surface-2)', cursor: clickable ? 'pointer' : 'default' }}
                  onClick={clickable ? () => goDetail(day.date, 1) : undefined}
                >
                  <button type="button" disabled={!clickable} className="text-[var(--hs-fs-micro)] font-semibold tabular-nums" style={{ color: future ? 'var(--hs-ink-4)' : 'var(--hs-ink)' }} aria-label={`${day.date}，${items.length} 次训练`} onClick={(e) => { e.stopPropagation(); if (clickable) goDetail(day.date, 1) }}>
                    {Number(day.date.slice(8))}
                  </button>
                  <div className="mt-1 flex flex-col gap-1">
                    {items.map((item) => (
                      <button
                        key={item.activity_id}
                        type="button"
                        className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-left text-[11px] font-medium leading-tight transition hover:brightness-95"
                        style={{ borderColor: item.color, background: `${item.color}14`, color: 'var(--hs-ink)' }}
                        title={`${item.name || item.label}${item.distance_km ? ` · ${item.distance_km}km` : ''}${item.duration_sec ? ` · ${fmtDurationClock(item.duration_sec)}` : ''}`}
                        aria-label={`${item.label}：查看第 ${item.seq} 次训练`}
                        onClick={(e) => { e.stopPropagation(); goDetail(day.date, item.seq) }}
                      >
                        <SportIcon sport={item.type} size={14} color={item.color} />
                        <span className="hidden truncate tabular-nums sm:inline">{pillText(item)}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )
            })}
          </div>
        ) : monthStats.list.length === 0 ? (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>该月暂无匹配的训练记录。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[var(--hs-fs-small)]">
              <thead>
                <tr style={{ color: 'var(--hs-ink-4)', borderBottom: '1px solid var(--hs-border)' }}>
                  {['日期 / 时间', '类型', '训练名称', '时长', '距离', '均心率'].map((h) => <th key={h} className="py-2 pr-3 whitespace-nowrap font-semibold">{h}</th>)}
                  <th className="py-2 whitespace-nowrap text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody>
                {monthStats.list.map(({ date, item }) => (
                  <tr key={item.activity_id} className="cursor-pointer border-b transition hover:bg-[var(--hs-surface-2)]" style={{ borderColor: 'var(--hs-border)' }} onClick={() => goDetail(date, item.seq)}>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums" style={{ color: 'var(--hs-ink-2)' }}>{date} {item.start_time || ''}</td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span className="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[var(--hs-fs-micro)] font-medium" style={{ borderColor: item.color, background: `${item.color}14`, color: 'var(--hs-ink)' }}>
                        <SportIcon sport={item.type} size={14} color={item.color} /><span>{item.label}</span>
                      </span>
                    </td>
                    <td className="py-2 pr-3 font-semibold" style={{ color: 'var(--hs-ink)' }}>{item.name || item.label}</td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">{item.duration_sec && item.duration_sec > 0 ? fmtDurationClock(item.duration_sec) : '—'}</td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">{item.distance_km != null && item.distance_km > 0 ? `${item.distance_km.toFixed(2)} km` : '—'}</td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">{item.avg_hr != null ? `${Math.round(item.avg_hr)} bpm` : '—'}</td>
                    <td className="py-2 whitespace-nowrap text-right text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-accent-ink)' }}>查看详情 →</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="hs-divider" />
      <TrainingLoadSection />
    </div>
  )
}
