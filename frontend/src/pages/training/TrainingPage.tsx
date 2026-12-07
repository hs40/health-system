/**
 * 运动训练月历页（三期 §7.2 / §7.3 / §7.7）。
 *
 * 状态全部由 URL query 驱动：ym（月份）+ type（筛选）。从详情返回时带上
 * 这两个参数即可恢复原月份与筛选；重新从导航进入（无 query）默认全部类型。
 */
import { useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { AthleteProfileResponse } from '../../api/types'
import { WEEKDAYS, todayISO } from '../../lib/date'
import { useTrainingCalendar } from '../../hooks/trainingQueries'
import type { CalendarDay, CalendarItem } from '../../api/training'
import { Chip } from '../../components/ui/badges'
import { Metric, Section } from '../../components/ui/layout'
import { SportIcon } from '../../components/ui/SportIcon'
import { TrainingLoadSection } from '../LoadPage'

const MUSCLE_17_META: Array<{ code: string; label: string; floor?: number }> = [
  { code: 'CHEST', label: '胸大肌', floor: 10 },
  { code: 'LATS', label: '背阔肌', floor: 10 },
  { code: 'QUADS', label: '股四头肌', floor: 10 },
  { code: 'GLUTES', label: '臀肌', floor: 8 },
  { code: 'HAMSTRINGS', label: '腘绳肌', floor: 6 },
  { code: 'SHOULDERS', label: '三角肌', floor: 8 },
  { code: 'TRICEPS', label: '肱三头肌', floor: 6 },
  { code: 'BICEPS', label: '肱二头肌', floor: 6 },
  { code: 'TRAPS', label: '斜方肌' },
  { code: 'LOWER_BACK', label: '下背部' },
  { code: 'ABS', label: '腹直肌' },
  { code: 'OBLIQUES', label: '腹斜肌' },
  { code: 'FOREARM', label: '前臂肌' },
  { code: 'HIPS', label: '髋屈肌' },
  { code: 'ABDUCTORS', label: '髋外展肌' },
  { code: 'ADDUCTORS', label: '髋内收肌' },
  { code: 'CALVES', label: '小腿肌' },
]

const EXERCISE_NAME_ZH: Record<string, string> = {
  'BENCH_PRESS/DUMBBELL_BENCH_PRESS': '哑铃卧推',
  'BENCH_PRESS/DUMBBELL_FLOOR_PRESS': '哑铃地板卧推',
  'BENCH_PRESS/BARBELL_FLOOR_PRESS': '杠铃地板卧推',
  'SQUAT/WEIGHTED_SQUAT': '负重深蹲',
  'SQUAT/GOBLET_SQUAT': '高脚杯深蹲',
  'SQUAT/DUMBBELL_SQUAT': '哑铃深蹲',
  'SQUAT/SUMO_SQUAT': '相扑深蹲',
  'DEADLIFT/ROMANIAN_DEADLIFT': '罗马尼亚硬拉',
  'DEADLIFT/DUMBBELL_ROMANIAN_DEADLIFT': '哑铃罗马尼亚硬拉',
  'DEADLIFT/DUMBBELL_DEADLIFT': '哑铃硬拉',
  'DEADLIFT/BARBELL_DEADLIFT': '杠铃硬拉',
  'DEADLIFT/ONE_ARM_ONE_LEG_DEADLIFT': '单臂单腿硬拉',
  'ROW/DUMBBELL_ROW': '哑铃划船',
  'ROW/BENT_OVER_ROW_WITH_DUMBELL': '俯身哑铃划船',
  'ROW/INVERTED_ROW': '反向划船',
  'SHOULDER_PRESS/OVERHEAD_DUMBBELL_PRESS': '哑铃过顶推举',
  'LUNGE/OVERHEAD_BULGARIAN_SPLIT_SQUAT': '过顶保加利亚分腿蹲',
  'LUNGE/SIDE_LUNGE': '侧弓步',
  'LUNGE/LUNGE': '弓箭步',
  'PUSH_UP/PUSH_UP': '俯卧撑',
  'PUSH_UP/DIAMOND_PUSH_UP': '钻石俯卧撑',
  'HIP_RAISE/BARBELL_HIP_THRUST_ON_FLOOR': '杠铃臀推',
}

function formatExerciseName(key: string): string {
  if (EXERCISE_NAME_ZH[key]) return EXERCISE_NAME_ZH[key]
  const [cat, sub] = key.split('/')
  return (sub || cat || key).replace(/_/g, ' ')
}

interface E1rmEntry {
  date: string
  e1rm_kg: number
  allometric_score?: number | null
  source_weight_kg?: number | null
  source_reps?: number | null
}

const WEEK_HEAD = WEEKDAYS.map((w) => w.replace('周', ''))

function currentYm(): string {
  return todayISO().slice(0, 7)
}

function shiftYm(ym: string, delta: number): string {
  const [y, m] = ym.split('-').map(Number)
  const d = new Date(y, (m ?? 1) - 1 + delta, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function fmtMinutes(sec?: number | null): string {
  if (!sec || sec <= 0) return ''
  return `${Math.max(1, Math.round(sec / 60))}′`
}

function fmtDurationClock(sec?: number | null): string {
  if (!sec || sec <= 0) return '—'
  const s = Math.round(sec)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
}

function pillText(item: CalendarItem): string {
  const dist = item.distance_km != null && item.distance_km > 0 ? `${item.distance_km.toFixed(1)}km` : ''
  const rawName = (item.name || item.label || '').trim()
  const title = dist || (rawName.length > 7 ? `${rawName.slice(0, 7)}…` : rawName)
  const minText = fmtMinutes(item.duration_sec)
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
    if (location.hash === '#load') {
      const el = document.getElementById('load')
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [location.hash])
  const { data, isLoading, isError } = useTrainingCalendar(ym, type)
  const capability = useQuery<AthleteProfileResponse, ApiError>({
    queryKey: ['coachCapability'],
    queryFn: () => api.get<AthleteProfileResponse>('/api/coach/capability'),
    retry: false,
  })
  const today = todayISO()

  const setParam = (next: Record<string, string>) => {
    const p = new URLSearchParams(params)
    Object.entries(next).forEach(([k, v]) => p.set(k, v))
    setParams(p)
  }

  /** 进入详情时把日历状态（ym/type）一并带过去，供 §7.7 返回恢复。 */
  const goDetail = (date: string, seq: number) => {
    const p = new URLSearchParams({ date, seq: String(seq), ym, type })
    navigate(`/training/detail?${p.toString()}`)
  }

  const cells = useMemo<(CalendarDay | null)[]>(() => {
    if (!data) return []
    const [y, m] = ym.split('-').map(Number)
    const lead = (new Date(y, (m ?? 1) - 1, 1).getDay() + 6) % 7
    return [...Array.from({ length: lead }, () => null), ...(data.days ?? [])]
  }, [data, ym])

  const monthStats = useMemo(() => {
    const allItems: { date: string; item: CalendarItem }[] = []
    let totalSec = 0
    let runKm = 0
    let strengthCount = 0
    for (const d of data?.days ?? []) {
      for (const item of d.items ?? []) {
        allItems.push({ date: d.date, item })
        totalSec += item.duration_sec ?? 0
        if (item.type === 'running' && item.distance_km) runKm += item.distance_km
        if (item.type === 'strength_training' || item.template === 'strength') strengthCount += 1
      }
    }
    return {
      totalCount: allItems.length,
      totalHours: totalSec / 3600,
      runKm,
      strengthCount,
      list: allItems.reverse(),
    }
  }, [data])

  const [year, month] = ym.split('-').map(Number)
  const loadV3 = ((capability.data?.metrics_summary ?? {})['load_v3'] ?? {}) as Record<string, unknown>
  const e1rmLatest = (loadV3['e1rm_latest'] ?? {}) as Record<string, E1rmEntry>
  const muscleSets8w = (loadV3['muscle_weekly_sets_8w'] ?? {}) as Record<string, number>
  const e1rmList = useMemo(
    () =>
      Object.entries(e1rmLatest).sort(([, a], [, b]) => (b.e1rm_kg ?? 0) - (a.e1rm_kg ?? 0)),
    [e1rmLatest],
  )
  const muscleRows = useMemo(
    () =>
      MUSCLE_17_META.map((m) => ({
        ...m,
        sets: Number(muscleSets8w[m.code] ?? 0),
      })),
    [muscleSets8w],
  )
  const maxMuscleSets = useMemo(
    () => Math.max(12, ...muscleRows.map((m) => m.sets)),
    [muscleRows],
  )

  return (
    <div className="mx-auto space-y-[var(--hs-gap)] px-4 sm:px-6" style={{ maxWidth: 'var(--hs-content-max)' }}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>
            运动训练
          </h1>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            按 Garmin 实际训练日期查看历史训练；点击单次训练进入心率、配速分段与肌群详情。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <a href="#load" className="hs-btn">
            ↓ 训练负荷
          </a>
          <div className="flex items-center gap-1 rounded-[var(--hs-r-sm)] border p-1" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}>
            <button
              type="button"
              className={`hs-btn ${view === 'calendar' ? 'hs-btn-active' : 'border-transparent'}`}
              onClick={() => setParam({ view: 'calendar' })}
            >
              月历视图
            </button>
            <button
              type="button"
              className={`hs-btn ${view === 'list' ? 'hs-btn-active' : 'border-transparent'}`}
              onClick={() => setParam({ view: 'list' })}
            >
              列表视图
            </button>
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
          right={
            <button
              type="button"
              className="hs-btn"
              onClick={() => setStrengthOpen((v) => !v)}
            >
              {strengthOpen ? '收起明细 ▴' : '展开明细 ▾'}
            </button>
          }
        >
          {strengthOpen && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
                    复合力量修正 e1RM 档案
                  </span>
                  <Chip tone="accent">共 {e1rmList.length} 项复合动作</Chip>
                </div>
                {e1rmList.length === 0 ? (
                  <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
                    暂无满足 r_eff ≤ 10 门控的复合力量 e1RM 记录。
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-[var(--hs-fs-small)]">
                      <thead>
                        <tr style={{ color: 'var(--hs-ink-4)', borderBottom: '1px solid var(--hs-border)' }}>
                          <th className="py-1.5 pr-2 font-semibold">复合动作</th>
                          <th className="py-1.5 pr-2 font-semibold">修正 e1RM</th>
                          <th className="py-1.5 pr-2 font-semibold">体重缩放力</th>
                          <th className="py-1.5 pr-2 font-semibold">实测来源</th>
                          <th className="py-1.5 text-right font-semibold">日期</th>
                        </tr>
                      </thead>
                      <tbody>
                        {e1rmList.slice(0, 8).map(([key, row]) => (
                          <tr key={key} className="border-b" style={{ borderColor: 'var(--hs-border)' }}>
                            <td className="py-1.5 pr-2 font-semibold" style={{ color: 'var(--hs-ink)' }}>
                              {formatExerciseName(key)}
                            </td>
                            <td className="py-1.5 pr-2 font-bold tabular-nums" style={{ color: 'var(--hs-accent-ink)' }}>
                              {row.e1rm_kg.toFixed(1)} kg
                            </td>
                            <td className="py-1.5 pr-2 tabular-nums" style={{ color: 'var(--hs-ink-2)' }}>
                              {row.allometric_score != null ? row.allometric_score.toFixed(2) : '—'}
                            </td>
                            <td className="py-1.5 pr-2 text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                              {row.source_weight_kg != null ? `${row.source_weight_kg}kg` : '—'}
                              {row.source_reps != null ? ` × ${row.source_reps}` : ''}
                            </td>
                            <td className="py-1.5 text-right text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-4)' }}>
                              {row.date.slice(5)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
                    近 8 周 17 肌群周均有效硬组数
                  </span>
                  <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
                    橙标提示低于增肌推荐下限
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
                  {muscleRows.map((m) => {
                    const low = m.floor != null && m.sets < m.floor
                    const pct = Math.min(100, Math.round((m.sets / maxMuscleSets) * 100))
                    return (
                      <div key={m.code} className="space-y-1">
                        <div className="flex items-baseline justify-between text-[var(--hs-fs-micro)]">
                          <span className="font-medium" style={{ color: 'var(--hs-ink-2)' }}>
                            {m.label}
                          </span>
                          <span
                            className="font-bold tabular-nums"
                            style={{ color: low ? 'var(--hs-p2)' : 'var(--hs-ink)' }}
                          >
                            {m.sets.toFixed(1)} 组
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full" style={{ background: 'var(--hs-surface-2)' }}>
                          <div
                            className="h-full rounded-full transition-all"
                            style={{
                              width: `${pct}%`,
                              background: low ? 'var(--hs-p2)' : 'var(--hs-accent)',
                            }}
                          />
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
          <button
            type="button"
            className="hs-btn"
            onClick={() => setParam({ ym: data?.prev_ym ?? shiftYm(ym, -1) })}
            aria-label="上一个月"
          >
            ← 上月
          </button>
          <button
            type="button"
            className="hs-btn"
            onClick={() => setParam({ ym: data?.next_ym ?? shiftYm(ym, 1) })}
            aria-label="下一个月"
          >
            下月 →
          </button>
          <button type="button" className="hs-btn" onClick={() => setParam({ ym: currentYm() })}>
            今天
          </button>
          <input
            type="month"
            className="hs-input"
            value={ym}
            onChange={(e) => e.target.value && setParam({ ym: e.target.value })}
            aria-label="选择年月"
          />
          <span className="text-[var(--hs-fs-small)] font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>
            {year} 年 {month} 月
          </span>
          <div className="ml-auto flex items-center gap-2">
            <label className="hs-label" htmlFor="training-type-filter">
              运动类型
            </label>
            <select
              id="training-type-filter"
              className="hs-input"
              value={type}
              onChange={(e) => setParam({ type: e.target.value })}
            >
              <option value="all">全部运动类型</option>
              {data?.types?.map((t) => (
                <option key={t.key} value={t.key}>
                  {t.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {isError && (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
            日历数据不可用，请稍后重试。
          </p>
        )}
        {isLoading && <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>加载中…</p>}

        {view === 'calendar' ? (
          <div className="grid grid-cols-7 gap-1.5">
            {WEEK_HEAD.map((w) => (
              <div key={w} className="hs-label py-1 text-center">
                {w}
              </div>
            ))}
            {cells.map((day, i) => {
              if (!day) return <div key={`e${i}`} />
              const items = day.items ?? []
              const future = day.date > today
              const clickable = !future && items.length > 0
              return (
                <div
                  key={day.date}
                  className="min-h-[88px] rounded-[var(--hs-r-sm)] border p-1.5"
                  style={{
                    borderColor: day.date === today ? 'var(--hs-accent)' : 'var(--hs-border)',
                    background: clickable ? 'var(--hs-surface)' : 'var(--hs-surface-2)',
                    cursor: clickable ? 'pointer' : 'default',
                  }}
                  onClick={clickable ? () => goDetail(day.date, 1) : undefined}
                >
                  <button
                    type="button"
                    disabled={!clickable}
                    className="text-[var(--hs-fs-micro)] font-semibold tabular-nums"
                    style={{ color: future ? 'var(--hs-ink-4)' : 'var(--hs-ink)' }}
                    aria-label={`${day.date}，${items.length} 次训练`}
                    onClick={(e) => {
                      e.stopPropagation()
                      if (clickable) goDetail(day.date, 1)
                    }}
                  >
                    {Number(day.date.slice(8))}
                  </button>
                  <div className="mt-1 flex flex-col gap-1">
                    {items.map((item) => (
                      <button
                        key={item.activity_id}
                        type="button"
                        className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-left text-[11px] font-medium leading-tight transition hover:brightness-95"
                        style={{
                          borderColor: item.color,
                          background: `${item.color}14`,
                          color: 'var(--hs-ink)',
                        }}
                        title={`${item.name || item.label}${item.distance_km ? ` · ${item.distance_km}km` : ''}${item.duration_sec ? ` · ${fmtDurationClock(item.duration_sec)}` : ''}`}
                        aria-label={`${item.label}：查看第 ${item.seq} 次训练`}
                        onClick={(e) => {
                          e.stopPropagation()
                          goDetail(day.date, item.seq)
                        }}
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
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
            该月暂无匹配的训练记录。
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[var(--hs-fs-small)]">
              <thead>
                <tr style={{ color: 'var(--hs-ink-4)', borderBottom: '1px solid var(--hs-border)' }}>
                  <th className="py-2 pr-3 whitespace-nowrap font-semibold">日期 / 时间</th>
                  <th className="py-2 pr-3 whitespace-nowrap font-semibold">类型</th>
                  <th className="py-2 pr-3 font-semibold">训练名称</th>
                  <th className="py-2 pr-3 whitespace-nowrap font-semibold">时长</th>
                  <th className="py-2 pr-3 whitespace-nowrap font-semibold">距离</th>
                  <th className="py-2 pr-3 whitespace-nowrap font-semibold">均心率</th>
                  <th className="py-2 whitespace-nowrap text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody>
                {monthStats.list.map(({ date, item }) => (
                  <tr
                    key={item.activity_id}
                    className="cursor-pointer border-b transition hover:bg-[var(--hs-surface-2)]"
                    style={{ borderColor: 'var(--hs-border)' }}
                    onClick={() => goDetail(date, item.seq)}
                  >
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums" style={{ color: 'var(--hs-ink-2)' }}>
                      {date} {item.start_time || ''}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span
                        className="inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[var(--hs-fs-micro)] font-medium"
                        style={{ borderColor: item.color, background: `${item.color}14`, color: 'var(--hs-ink)' }}
                      >
                        <SportIcon sport={item.type} size={14} color={item.color} />
                        <span>{item.label}</span>
                      </span>
                    </td>
                    <td className="py-2 pr-3 font-semibold" style={{ color: 'var(--hs-ink)' }}>
                      {item.name || item.label}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">
                      {fmtDurationClock(item.duration_sec)}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">
                      {item.distance_km != null && item.distance_km > 0 ? `${item.distance_km.toFixed(2)} km` : '—'}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">
                      {item.avg_hr != null ? `${Math.round(item.avg_hr)} bpm` : '—'}
                    </td>
                    <td className="py-2 whitespace-nowrap text-right text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-accent-ink)' }}>
                      查看详情 →
                    </td>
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
