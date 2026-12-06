/**
 * 滚动 12 周计划页：先 AI 能力基线评估，再结合 5 项优先级目标与夜班排班制定/滚动 12 周计划。
 */
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../api/client'
import type {
  AthleteProfileResponse,
  BenchmarkCreateRequest,
  BenchmarkListResponse,
  Plan12Week,
  Plan12WeekGenerateRequest,
  WeeklyPlan,
} from '../api/types'
import { SessionPrescription } from '../components/plan/weekly/SessionPrescription'
import type { FullSession } from '../components/plan/weekly/format'
import { Chip } from '../components/ui/badges'
import { Page, Section } from '../components/ui/layout'
import { WEEKDAYS, addDays, mondayOf, todayISO } from '../lib/date'
import { sportLabel } from '../lib/sports'

const PHASE: Record<string, { label: string; tone: 'neutral' | 'p3' | 'p2' | 'p4' }> = {
  base: { label: '基础期', tone: 'neutral' },
  build: { label: '强化期', tone: 'p3' },
  peak: { label: '峰值期', tone: 'p2' },
  deload: { label: '减量恢复周', tone: 'p4' },
  transition: { label: '过渡恢复周', tone: 'p4' },
}

const GOAL_ORDER = ['cardio', 'fatLossMuscle', 'flexibility', 'muscleEndurance', 'maxStrength'] as const

const GOAL_LABEL: Record<string, string> = {
  cardio: '提升心肺功能',
  fatLossMuscle: '减脂增肌',
  fat_loss_muscle: '减脂增肌',
  fatLoss: '减脂增肌',
  flexibility: '提高柔韧度',
  muscleEndurance: '提高肌肉耐力',
  muscle_endurance: '提高肌肉耐力',
  maxStrength: '提高最大力量',
  max_strength: '提高最大力量',
  endurance: '耐力',
  strength: '力量',
  recovery: '恢复',
}

function asStr(v: unknown, fallback = '—'): string {
  return typeof v === 'string' && v.trim() ? v : fallback
}

function asNum(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

function cleanCapText(s: string): string {
  return s
    .replace(/（?mobility_count\s*=\s*(\d+)）?/gi, '柔韧训练 $1 次')
    .replace(/（?rest_days_streak\s*=\s*(\d+)）?/gi, '连续休息 $1 天')
    .replace(/\((?:[a-z]+_[a-z0-9_]+)=[^)]+\)/gi, '')
    .trim()
}

function splitBullets(arr: string[]): string[] {
  return arr
    .flatMap((item) => item.split(/[；;\n]+/))
    .map((s) => cleanCapText(s))
    .filter(Boolean)
}

export default function Plan12wPage() {
  const qc = useQueryClient()
  const currentMonday = mondayOf(todayISO())
  const [openWeek, setOpenWeek] = useState<string | null>(null)
  const [capExpanded, setCapExpanded] = useState(true)
  const [nightShifts, setNightShifts] = useState<string[]>([])
  const [nightInit, setNightInit] = useState(false)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)

  const twoWeekDates = useMemo(
    () => Array.from({ length: 14 }, (_, i) => addDays(currentMonday, i)),
    [currentMonday],
  )

  const capability = useQuery<AthleteProfileResponse, ApiError>({
    queryKey: ['coachCapability'],
    queryFn: () => api.get<AthleteProfileResponse>('/api/coach/capability'),
    retry: false,
  })

  const plan = useQuery<Plan12Week, ApiError>({
    queryKey: ['plan12w'],
    queryFn: () => api.get<Plan12Week>('/api/reports/plan12w'),
    retry: false,
  })

  useEffect(() => {
    if (!nightInit && plan.data?.night_shift_days) {
      setNightShifts(plan.data.night_shift_days)
      setNightInit(true)
    }
  }, [nightInit, plan.data?.night_shift_days])

  const assess = useMutation<AthleteProfileResponse, ApiError>({
    mutationFn: () => api.post<AthleteProfileResponse>('/api/coach/capability/assess?use_llm=true', {}),
    onSuccess: (res) => {
      qc.setQueryData(['coachCapability'], res)
      setStatusMsg(`已完成历史能力基线评估（回溯 ${res.history_days} 天，模型 ${res.model_used || 'local'}）`)
      void qc.invalidateQueries({ queryKey: ['coachCapability'] })
    },
    onError: (e) => setStatusMsg(`能力评估失败：[${e.code}] ${e.message}`),
  })

  const roll = useMutation<Plan12Week, ApiError>({
    mutationFn: () => {
      const body: Plan12WeekGenerateRequest = {
        start_date: currentMonday,
        night_shift_days: nightShifts,
        roll_from_previous: true,
        use_llm: true,
      }
      return api.post<Plan12Week>('/api/reports/plan12w/generate', body)
    },
    onSuccess: (res) => {
      setOpenWeek(res.start_date)
      setStatusMsg('已完成 12 周计划制定/滚动更新（仅更新本地计划与前两周草案，未写入佳明）')
      void qc.invalidateQueries({ queryKey: ['plan12w'] })
      void qc.invalidateQueries({ queryKey: ['weeklyPlan'] })
    },
    onError: (e) => setStatusMsg(`滚动更新失败：[${e.code}] ${e.message}`),
  })

  const toggleNightShift = (d: string) => {
    setNightShifts((prev) => (prev.includes(d) ? prev.filter((x) => x !== d) : [...prev, d].sort()))
  }

  const cap = capability.data
  const capAi = (cap?.ai_assessment ?? {}) as Record<string, unknown>
  const capMetrics = (cap?.metrics_summary ?? {}) as Record<string, unknown>
  const capRecent = (capMetrics['recent_84d'] ?? capMetrics['recent'] ?? {}) as Record<string, unknown>
  const capPeaks = (capMetrics['all_time_peaks'] ?? capMetrics['peaks'] ?? {}) as Record<string, unknown>
  const recentRun = (capRecent['running'] ?? {}) as Record<string, unknown>
  const recentStr = (capRecent['strength'] ?? {}) as Record<string, unknown>
  const recentLoad = (capRecent['load_state'] ?? {}) as Record<string, unknown>
  const guidelines = (capAi['starting_guidelines'] ?? {}) as Record<string, unknown>

  const aerobicLevel = cleanCapText(asStr(capAi['aerobic_level'] ?? capAi['cardio_level'] ?? capAi['aerobic_tier']))
  const strengthLevel = cleanCapText(asStr(capAi['strength_level'] ?? capAi['strength_tier']))
  const flexibilityLevel = cleanCapText(asStr(capAi['flexibility_level'], ''))
  const runCount = asNum(recentRun['count'] ?? capRecent['running_sessions'])
  const runWeeklyKm = asNum(recentRun['weekly_avg_km'])
  const runAvgHr = asNum(recentRun['avg_hr'])
  const strCount = asNum(recentStr['count'] ?? capRecent['strength_sessions'])
  const mobCount = asNum(capRecent['mobility_count'])
  const weeklyAvg = asNum(capRecent['weekly_avg_sessions'])
  const ctlVal = asNum(recentLoad['ctl'])
  const targetFreq = asNum(guidelines['weekly_sessions_target'])
  const longestRunKm = asNum(capPeaks['longest_run_km'])
  const best28dRhr = asNum(capPeaks['best_28d_rhr'])
  const dumbbellNote = asStr(guidelines['dumbbell_start_note'], '')
  const capStrengths = Array.isArray(capAi['strengths'])
    ? (capAi['strengths'] as unknown[]).map((x) => asStr(x, '')).filter(Boolean)
    : []
  const capWeaknesses = Array.isArray(capAi['weaknesses'])
    ? (capAi['weaknesses'] as unknown[]).map((x) => asStr(x, '')).filter(Boolean)
    : []
  const capRecs = Array.isArray(capAi['recommendations'])
    ? (capAi['recommendations'] as unknown[]).map((x) => asStr(x, '')).filter(Boolean)
    : []
  const capNotFound = capability.error instanceof ApiError && capability.error.status === 404

  const d = plan.data
  const version = (d?.strategy?.['strategy_version_number'] as string | undefined) ?? null
  const priorities =
    d?.goal_priorities && d.goal_priorities.length > 0
      ? d.goal_priorities
      : [...GOAL_ORDER]
  const sortedGoalWeights = Object.entries(d?.goal_weights ?? {}).sort(([a], [b]) => {
    const ia = GOAL_ORDER.indexOf(a as (typeof GOAL_ORDER)[number])
    const ib = GOAL_ORDER.indexOf(b as (typeof GOAL_ORDER)[number])
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib)
  })
  const nightWeeks = [twoWeekDates.slice(0, 7), twoWeekDates.slice(7, 14)]

  return (
    <Page className="space-y-[var(--hs-gap)] py-[var(--hs-gap)]">
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>
          12 周滚动训练计划
        </h1>
        {d && (
          <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            起点 {d.start_date}（周一） · 共 {(d.weeks ?? []).length} 周 · 每 4 周减量评估
            {version ? ` · 策略版本 ${version}` : ''}
          </span>
        )}
        <div className="ml-auto flex flex-wrap gap-2">
          <button
            className="hs-btn"
            onClick={() => assess.mutate()}
            disabled={assess.isPending || roll.isPending}
          >
            {assess.isPending ? '评估中…' : '回溯历史并评估运动能力'}
          </button>
          <button
            className="hs-btn hs-btn-primary"
            onClick={() => roll.mutate()}
            disabled={roll.isPending || assess.isPending}
          >
            {roll.isPending ? '滚动生成中…' : '制定 / 滚动更新 12 周计划'}
          </button>
        </div>
      </div>

      {statusMsg && (
        <div
          className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-small)]"
          style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}
        >
          {statusMsg}
        </div>
      )}

      {/* 1. AI 历史运动能力基线评估 */}
      <Section
        title="AI 历史运动能力基线评估"
        hint="以本地群晖历史数据为唯一数据源：近期 8–12 周训练密度 + 全历史峰值能力，先定基线再排 12 周课表"
        right={
          cap ? (
            <button
              type="button"
              className="hs-btn"
              onClick={() => setCapExpanded((v) => !v)}
            >
              {capExpanded ? '收起评估 ▴' : '展开评估 ▾'}
            </button>
          ) : undefined
        }
      >
        {capability.isLoading && <div className="hs-skeleton h-20" />}
        {capability.error && !capNotFound && (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
            读取能力基线失败：[{(capability.error as ApiError).code}] {(capability.error as ApiError).message}
          </p>
        )}
        {capNotFound && !cap && (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            尚未生成历史运动能力评估。建议先点击右上角「回溯历史并评估运动能力」，让 AI 基于历史 Garmin 数据定档后再制定 12 周计划。
          </p>
        )}
        {cap && !capExpanded && (
          <div
            className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-small)]"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}
          >
            <span>
              心肺：{aerobicLevel} · 力量：{strengthLevel} · 近 12 周 {runCount ?? '—'} 次跑 / {strCount ?? '—'} 次力量
            </span>
            <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              已收起，点击右上角「展开评估」查看明细与建议
            </span>
          </div>
        )}
        {cap && capExpanded && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
              <Chip tone="accent">回溯 {cap.history_days} 天（近窗 {cap.window_recent_days} 天）</Chip>
              <Chip tone="neutral">模型 {cap.model_used || 'local-fallback'}</Chip>
              <span>评估时间 {new Date(cap.assessed_at).toLocaleString('zh-CN', { hour12: false })}</span>
            </div>

            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>心肺水平</div>
                <div className="mt-0.5 text-[var(--hs-fs-small)] font-semibold leading-snug" style={{ color: 'var(--hs-ink)' }}>
                  {aerobicLevel}
                </div>
                {(runAvgHr != null || ctlVal != null) && (
                  <div className="mt-1 text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                    {runAvgHr != null ? `均心率 ${runAvgHr.toFixed(0)} bpm` : ''}
                    {runAvgHr != null && ctlVal != null ? ' · ' : ''}
                    {ctlVal != null ? `CTL ${ctlVal.toFixed(1)}` : ''}
                  </div>
                )}
              </div>
              <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>力量与耐力</div>
                <div className="mt-0.5 text-[var(--hs-fs-small)] font-semibold leading-snug" style={{ color: 'var(--hs-ink)' }}>
                  {strengthLevel}
                </div>
                {flexibilityLevel && (
                  <div className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                    {flexibilityLevel}
                  </div>
                )}
              </div>
              <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>近 12 周跑量 / 力量</div>
                <div className="mt-0.5 text-[var(--hs-fs-small)] font-semibold leading-snug tabular-nums" style={{ color: 'var(--hs-ink)' }}>
                  {runCount ?? '—'} 次跑{runWeeklyKm != null ? `（周均 ${runWeeklyKm.toFixed(1)} km）` : ''} · {strCount ?? '—'} 次力量
                </div>
                {(weeklyAvg != null || mobCount != null) && (
                  <div className="mt-1 text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                    {weeklyAvg != null ? `周均 ${weeklyAvg.toFixed(1)} 练` : ''}
                    {weeklyAvg != null && mobCount != null ? ' · ' : ''}
                    {mobCount != null ? `柔韧 ${mobCount} 次` : ''}
                  </div>
                )}
              </div>
              <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>推荐周频 / 历史峰值</div>
                <div className="mt-0.5 text-[var(--hs-fs-small)] font-semibold leading-snug tabular-nums" style={{ color: 'var(--hs-ink)' }}>
                  {targetFreq != null ? `${targetFreq} 天/周` : asStr(capAi['recommended_weekly_freq'], '4~5 天/周')}
                  {longestRunKm != null ? ` · 最长 ${longestRunKm.toFixed(1)}km` : ''}
                </div>
                {best28dRhr != null && (
                  <div className="mt-1 text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                    最佳 28 天 RHR {best28dRhr.toFixed(1)} bpm
                  </div>
                )}
              </div>
            </div>

            {asStr(capAi['summary'] ?? capAi['narrative'], '') && (
              <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
                {cleanCapText(asStr(capAi['summary'] ?? capAi['narrative']))}
              </p>
            )}

            {dumbbellNote && (
              <div
                className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
                style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}
              >
                <span className="font-semibold">哑铃起步建议：</span>
                {cleanCapText(dumbbellNote)}
              </div>
            )}

            {(capStrengths.length > 0 || capWeaknesses.length > 0 || capRecs.length > 0) && (
              <div className="grid gap-3 md:grid-cols-3 text-[var(--hs-fs-micro)]">
                <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                  <div className="font-bold" style={{ color: 'var(--hs-p4)' }}>优势</div>
                  <ul className="mt-1.5 space-y-1 leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
                    {splitBullets(capStrengths).map((item, idx) => (
                      <li key={idx}>• {item}</li>
                    ))}
                  </ul>
                </div>
                <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                  <div className="font-bold" style={{ color: 'var(--hs-p2)' }}>短板</div>
                  <ul className="mt-1.5 space-y-1 leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
                    {splitBullets(capWeaknesses).map((item, idx) => (
                      <li key={idx}>• {item}</li>
                    ))}
                  </ul>
                </div>
                <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                  <div className="font-bold" style={{ color: 'var(--hs-accent-ink)' }}>关键建议</div>
                  <ul className="mt-1.5 space-y-1 leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
                    {splitBullets(capRecs).map((item, idx) => (
                      <li key={idx}>• {item}</li>
                    ))}
                  </ul>
                </div>
              </div>
            )}
          </div>
        )}
      </Section>

      {/* 2. 夜班排班勾选与五项目标优先级 */}
      <Section
        title="排班与目标约束（发版前核对）"
        hint="不区分工作日与周末，训练日按夜班分布均匀错峰；勾选未来 14 天内的夜班日后点击「制定 / 滚动更新」自动避开夜班次日高强度"
      >
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-3)' }}>
              目标严格顺序：
            </span>
            {priorities.map((key, i) => (
              <Chip key={key} tone={i === 0 ? 'accent' : 'neutral'}>
                {i + 1}. {GOAL_LABEL[key] ?? key}
              </Chip>
            ))}
            <span className="ml-auto text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              每周 4–5 练（2–3跑 + 2力量，留足恢复 · 力量建议 19:30 前完成） · 每次 40–60 min
            </span>
          </div>

          <div>
            <div className="mb-1.5 text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-3)' }}>
              未来两周夜班勾选（已选 {nightShifts.length} 天，一周一行对齐）：
            </div>
            <div className="overflow-x-auto">
              <div className="min-w-[660px] space-y-2">
                {nightWeeks.map((weekDates, wIdx) => (
                  <div key={wIdx} className="grid grid-cols-[112px_repeat(7,minmax(0,1fr))] items-center gap-1.5">
                    <span className="whitespace-nowrap text-[var(--hs-fs-micro)] font-semibold tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>
                      第 {wIdx + 1} 周（{weekDates[0]?.slice(5)}）
                    </span>
                    {weekDates.map((dt, dIdx) => {
                      const active = nightShifts.includes(dt)
                      const wd = WEEKDAYS[dIdx] ?? ''
                      return (
                        <button
                          key={dt}
                          type="button"
                          onClick={() => toggleNightShift(dt)}
                          className="flex h-9 items-center justify-center whitespace-nowrap rounded-[var(--hs-r-sm)] border px-2 text-center text-[var(--hs-fs-micro)] tabular-nums transition"
                          style={{
                            borderColor: active ? 'var(--hs-p2)' : 'var(--hs-border)',
                            background: active ? 'var(--hs-p2-soft)' : 'var(--hs-surface)',
                            color: active ? 'var(--hs-p2)' : 'var(--hs-ink-2)',
                            fontWeight: active ? 700 : 500,
                          }}
                        >
                          {dt.slice(5)} {wd}
                          {active ? ' · 夜' : ''}
                        </button>
                      )
                    })}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      </Section>

      {plan.isLoading && <div className="hs-card hs-skeleton h-32" />}

      {plan.error && (
        <div className="hs-card">
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
            读取失败：[{plan.error.code}] {plan.error.message}
          </p>
        </div>
      )}

      {d && (
        <>
          <Section title="目标资源权重" hint="根据五项长期目标严格降序分配每周心肺 / 力量减脂增肌 / 柔韧占比">
            <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
              {sortedGoalWeights.map(([k, v], idx) => (
                <div key={k} className="flex items-baseline gap-1.5">
                  <span className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
                    {idx + 1}. {GOAL_LABEL[k] ?? k}
                  </span>
                  <span
                    className="text-[var(--hs-fs-h3)] font-bold"
                    style={{ color: 'var(--hs-ink)', fontFamily: 'var(--hs-font-num)' }}
                  >
                    {(v * 100).toFixed(0)}%
                  </span>
                </div>
              ))}
            </div>
            {d.roll_summary && (
              <p className="mt-2 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-2)' }}>
                <span className="font-semibold">本周滚动说明：</span>
                {d.roll_summary}
              </p>
            )}
          </Section>

          <Section
            title="12+1 周双层周期化安排"
            hint="W1–W2 生成精细日课表，W3–W12 宏观大纲 + W13 过渡休整周；点击任一周查看 7 天明细"
          >
            <div className="overflow-x-auto">
              <table className="w-full text-[var(--hs-fs-small)]">
                <thead>
                  <tr
                    className="text-left text-[var(--hs-fs-micro)]"
                    style={{ color: 'var(--hs-ink-4)', borderBottom: '1px solid var(--hs-border)' }}
                  >
                    <th className="py-2 pr-3 whitespace-nowrap font-semibold">周次</th>
                    <th className="py-2 pr-3 whitespace-nowrap font-semibold">起止</th>
                    <th className="py-2 pr-3 whitespace-nowrap font-semibold">阶段</th>
                    <th className="py-2 pr-3 font-semibold">周期重点</th>
                    <th className="py-2 pr-3 whitespace-nowrap font-semibold">课次配比</th>
                    <th className="py-2 pr-3 whitespace-nowrap text-right font-semibold">目标负荷</th>
                    <th className="py-2 whitespace-nowrap text-right font-semibold">明细</th>
                  </tr>
                </thead>
                <tbody>
                  {(d.weeks ?? []).map((w) => {
                    const isCurrent = w.week_start === currentMonday
                    const open = openWeek === w.week_start
                    const phase = PHASE[w.phase] ?? { label: w.phase, tone: 'neutral' as const }
                    return (
                      <Fragment key={w.week_index}>
                        <tr
                          className="cursor-pointer transition hover:bg-[var(--hs-surface-2)]"
                          style={{
                            borderBottom: '1px solid var(--hs-border)',
                            background: isCurrent
                              ? 'var(--hs-accent-soft)'
                              : open
                                ? 'var(--hs-surface-2)'
                                : undefined,
                          }}
                          onClick={() => setOpenWeek(open ? null : w.week_start)}
                          aria-expanded={open}
                        >
                          <td className="py-2.5 pr-3 whitespace-nowrap font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>
                            W{w.week_index}
                            {isCurrent && (
                              <span
                                className="ml-1.5 text-[var(--hs-fs-micro)]"
                                style={{ color: 'var(--hs-accent-ink)' }}
                              >
                                本周
                              </span>
                            )}
                          </td>
                          <td
                            className="py-2.5 pr-3 whitespace-nowrap text-[var(--hs-fs-micro)] tabular-nums"
                            style={{ color: 'var(--hs-ink-3)' }}
                          >
                            {w.week_start.slice(5)} ~ {w.week_end.slice(5)}
                          </td>
                          <td className="py-2.5 pr-3 whitespace-nowrap">
                            <Chip tone={phase.tone}>{phase.label}</Chip>
                          </td>
                          <td className="py-2.5 pr-3" style={{ color: 'var(--hs-ink-2)' }}>
                            {w.focus}
                          </td>
                          <td className="py-2.5 pr-3 whitespace-nowrap text-[var(--hs-fs-micro)] tabular-nums" style={{ color: 'var(--hs-ink-2)' }}>
                            跑{w.running_sessions} · 力{w.strength_sessions} · 伸{w.mobility_sessions}
                          </td>
                          <td
                            className="py-2.5 pr-3 text-right font-semibold whitespace-nowrap tabular-nums"
                            style={{ color: 'var(--hs-ink)' }}
                          >
                            {w.target_load_factor.toFixed(2)}×
                          </td>
                          <td
                            className="py-2.5 text-right whitespace-nowrap text-[var(--hs-fs-micro)] font-semibold"
                            style={{ color: 'var(--hs-accent-ink)' }}
                          >
                            {open ? '收起 ▲' : '展开 ▼'}
                          </td>
                        </tr>
                        {open && (
                          <tr>
                            <td colSpan={7} className="pb-4 pt-2">
                              <div className="mb-2.5 grid gap-2 sm:grid-cols-2">
                                <div
                                  className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
                                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
                                >
                                  <span className="font-bold" style={{ color: 'var(--hs-ink)' }}>核心关键课：</span>
                                  <span style={{ color: 'var(--hs-ink-2)' }}>{w.key_workout || '—'}</span>
                                </div>
                                <div
                                  className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
                                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
                                >
                                  <span className="font-bold" style={{ color: 'var(--hs-ink)' }}>滚动适配：</span>
                                  <span style={{ color: 'var(--hs-ink-2)' }}>
                                    {w.adaptation_note || (w.evaluation_due ? '第 4/8/12 周评估减量' : '常规推进')}
                                  </span>
                                </div>
                              </div>
                              <WeekDays weekStart={w.week_start} />
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <p className="mt-3 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              负荷为相对系数（1.00× 为基线）；第 4/8/12 周为评估与减量恢复周。下一次滚动更新起点：
              {addDays(currentMonday, 7)}。
            </p>
          </Section>
        </>
      )}

      <BenchmarkQuickCard />
    </Page>
  )
}

function BenchmarkQuickCard() {
  const qc = useQueryClient()
  const [metricKey, setMetricKey] = useState('lthr_bpm')
  const [val, setVal] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const bmQ = useQuery<BenchmarkListResponse, ApiError>({
    queryKey: ['coachBenchmarks'],
    queryFn: () => api.get<BenchmarkListResponse>('/api/coach/benchmarks'),
  })
  const submit = useMutation({
    mutationFn: () => {
      const catMap: Record<string, [string, string]> = {
        lthr_bpm: ['aerobic', 'bpm'],
        cooper_12min_m: ['aerobic', 'm'],
        pullup_stage: ['pullup', 'stage'],
        dead_hang_sec: ['muscular_endurance', 'sec'],
        pushups_reps: ['muscular_endurance', 'reps'],
        plank_sec: ['muscular_endurance', 'sec'],
        sit_and_reach_cm: ['flexibility', 'cm'],
        ankle_dorsiflexion_cm: ['flexibility', 'cm'],
      }
      const [category, unit] = catMap[metricKey] ?? ['aerobic', '']
      const payload: BenchmarkCreateRequest = {
        category,
        metric_key: metricKey,
        value: Number(val),
        unit,
      }
      return api.post('/api/coach/benchmarks', payload)
    },
    onSuccess: () => {
      setVal('')
      setMsg('已保存并自动校准阈值/阶段参数')
      void qc.invalidateQueries({ queryKey: ['coachBenchmarks'] })
      void qc.invalidateQueries({ queryKey: ['opsConfig'] })
    },
    onError: (e: ApiError) => setMsg(`保存失败：${e.message}`),
  })
  const evalData = bmQ.data?.evaluation as Record<string, unknown> | undefined
  const pullupInfo = (evalData?.['pullup'] ?? {}) as Record<string, unknown>
  const items = bmQ.data?.items ?? []

  return (
    <Section
      title="客观基准测试录入与 Tier 1 进阶跟踪"
      hint={`引体四阶当前 Stage ${String(pullupInfo['stage'] ?? 1)} · 录入 LTHR/悬吊/柔韧后自动同步到运动档案`}
    >
      <div className="flex flex-wrap items-end gap-2">
        <label className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
          指标项
          <select
            className="ml-1.5 rounded border px-2 py-1 text-[var(--hs-fs-small)]"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}
            value={metricKey}
            onChange={(e) => setMetricKey(e.target.value)}
          >
            <option value="lthr_bpm">30min 乳酸阈值心率 (LTHR, bpm)</option>
            <option value="cooper_12min_m">12min 跑测试距离 (m)</option>
            <option value="pullup_stage">居家引体四阶阶段 (1–4)</option>
            <option value="dead_hang_sec">单杠静止悬吊秒数 (sec)</option>
            <option value="pushups_reps">标准俯卧撑连续次数 (reps)</option>
            <option value="plank_sec">平板支撑秒数 (sec)</option>
            <option value="sit_and_reach_cm">坐位体前屈 (cm)</option>
            <option value="ankle_dorsiflexion_cm">靠墙踝背屈测试 (cm)</option>
          </select>
        </label>
        <label className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
          实测数值
          <input
            type="number"
            step="0.1"
            className="ml-1.5 w-28 rounded border px-2 py-1 text-[var(--hs-fs-small)]"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}
            value={val}
            onChange={(e) => setVal(e.target.value)}
            placeholder="数值"
          />
        </label>
        <button
          type="button"
          className="hs-btn hs-btn-primary"
          disabled={!val || !Number.isFinite(Number(val)) || submit.isPending}
          onClick={() => submit.mutate()}
        >
          {submit.isPending ? '录入中…' : '录入测试'}
        </button>
        {msg && <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>{msg}</span>}
      </div>
      {items.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2 text-[var(--hs-fs-micro)]">
          {items.slice(0, 6).map((it) => (
            <span
              key={it.id}
              className="rounded border px-2 py-1 tabular-nums"
              style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
            >
              {it.test_date} · {it.metric_key}: <b>{it.value}</b> {it.unit}
            </span>
          ))}
        </div>
      )}
    </Section>
  )
}

/** 展开区：读取该周周计划并渲染 7 天（只读，不触发生成） */
function WeekDays({ weekStart }: { weekStart: string }) {
  const [selectedDay, setSelectedDay] = useState<string | null>(null)
  const q = useQuery<WeeklyPlan, ApiError>({
    queryKey: ['plan12w', 'week', weekStart],
    queryFn: () => api.get<WeeklyPlan>(`/api/plan/weekly/${weekStart}`),
    retry: false,
  })

  if (q.isLoading) return <div className="hs-skeleton h-20" />

  if (q.error) {
    const notFound = q.error instanceof ApiError && q.error.status === 404
    return (
      <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
        {notFound
          ? '该周属于远期宏观规划（目前先精细排定 W1–W2 日课表，随每周滚动自动展开）。'
          : `读取失败：[${q.error.code}] ${q.error.message}`}
      </p>
    )
  }

  const days = q.data?.days ?? []
  const picked = days.find((d) => d.date === selectedDay)?.session as FullSession | undefined

  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {days.map((day) => {
          const s = day.session
          const active = selectedDay === day.date && Boolean(s)
          return (
            <div
              key={day.date}
              onClick={() => s && setSelectedDay((cur) => (cur === day.date ? null : day.date))}
              className={`rounded-[var(--hs-r-sm)] border p-2 ${s ? 'cursor-pointer' : ''}`}
              style={{
                borderColor: active ? 'var(--hs-accent)' : 'var(--hs-border)',
                background: active
                  ? 'var(--hs-accent-soft)'
                  : s
                    ? 'var(--hs-surface)'
                    : 'var(--hs-surface-2)',
              }}
            >
              <div className="flex items-baseline justify-between gap-1">
                <span className="text-[var(--hs-fs-micro)] font-bold" style={{ color: 'var(--hs-ink-2)' }}>
                  {WEEKDAYS[day.weekday] ?? ''}
                </span>
                <span className="text-[10px]" style={{ color: 'var(--hs-ink-4)' }}>
                  {day.date.slice(5)}
                </span>
              </div>
              {s ? (
                <>
                  <div
                    className="mt-1 text-[var(--hs-fs-small)] font-semibold leading-snug"
                    style={{ color: 'var(--hs-ink)' }}
                  >
                    {s.name}
                  </div>
                  <div className="mt-1 text-[10px] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
                    {sportLabel(s.sport)}
                    {s.target_hr_zone ? ` · ${s.target_hr_zone}` : ''}
                    {s.duration_min ? ` · ${s.duration_min}min` : ''}
                  </div>
                </>
              ) : (
                <div className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
                  休息
                </div>
              )}
              {day.is_night_shift && (
                <div className="mt-1">
                  <Chip tone="p2">夜班</Chip>
                </div>
              )}
            </div>
          )
        })}
      </div>

      {picked && (
        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5 text-[var(--hs-fs-small)]"
          style={{ borderColor: 'var(--hs-accent)', background: 'var(--hs-accent-soft)' }}
        >
          <div className="mb-1 flex items-center justify-between">
            <span className="font-bold" style={{ color: 'var(--hs-accent-ink)' }}>
              {picked.name} · 结构化处方明细
            </span>
            <button
              type="button"
              className="text-[var(--hs-fs-micro)]"
              style={{ color: 'var(--hs-ink-3)' }}
              onClick={() => setSelectedDay(null)}
            >
              收起
            </button>
          </div>
          <SessionPrescription s={picked} />
        </div>
      )}
    </div>
  )
}
