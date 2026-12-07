/**
 * 滚动 12 周计划页：展示五项长期目标进展，结合季节配比与夜班排班确定性生成/滚动 12 周计划，
 * 并基于既往训练数据自动生成客观基准与缺失项测试训练课。
 */
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../api/client'
import type {
  AthleteProfileResponse,
  BenchmarkListResponse,
  BenchmarkScheduleTestResponse,
  Plan12Week,
  Plan12WeekGenerateRequest,
  WeekPlanDay,
  WeeklyPlan,
  WeeklySyncGarminResponse,
} from '../api/types'
import { DayCard } from '../components/plan/weekly/DayCard'
import { SessionPrescription } from '../components/plan/weekly/SessionPrescription'
import { WeekHeader } from '../components/plan/weekly/WeekHeader'
import { STATUS_LABEL, type FullSession } from '../components/plan/weekly/format'
import { GoalProgressGrid } from '../components/reports/shared'
import { Chip } from '../components/ui/badges'
import { Page, Section } from '../components/ui/layout'
import { SportIcon } from '../components/ui/SportIcon'
import { WEEKDAYS, addDays, mondayOf, todayISO } from '../lib/date'
import type { GoalProgress } from '../lib/reports'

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

export default function Plan12wPage() {
  const qc = useQueryClient()
  const currentMonday = mondayOf(todayISO())
  const [openWeeks, setOpenWeeks] = useState<string[]>([currentMonday])
  const [nightShifts, setNightShifts] = useState<string[]>([])
  const [nightInit, setNightInit] = useState(false)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)

  const toggleWeek = (ws: string) =>
    setOpenWeeks((prev) => (prev.includes(ws) ? prev.filter((x) => x !== ws) : [...prev, ws]))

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

  const roll = useMutation<Plan12Week, ApiError>({
    mutationFn: () => {
      const body: Plan12WeekGenerateRequest = {
        start_date: currentMonday,
        night_shift_days: nightShifts,
        roll_from_previous: true,
        use_llm: false,
      }
      return api.post<Plan12Week>('/api/reports/plan12w/generate', body)
    },
    onSuccess: (res) => {
      setOpenWeeks((prev) => (prev.includes(res.start_date) ? prev : [res.start_date, ...prev]))
      setStatusMsg('已完成 12 周计划制定/滚动更新（仅更新本地计划与前两周草案，未写入佳明）')
      void qc.invalidateQueries({ queryKey: ['plan12w'] })
      void qc.invalidateQueries({ queryKey: ['plan12w', 'week'] })
      void qc.invalidateQueries({ queryKey: ['weeklyPlan'] })
      void qc.invalidateQueries({ queryKey: ['coachCapability'] })
    },
    onError: (e) => setStatusMsg(`滚动更新失败：[${e.code}] ${e.message}`),
  })

  const toggleNightShift = (d: string) => {
    setNightShifts((prev) => (prev.includes(d) ? prev.filter((x) => x !== d) : [...prev, d].sort()))
  }

  const cap = capability.data
  const capMetrics = (cap?.metrics_summary ?? {}) as Record<string, unknown>
  const goalProgress28d = (capMetrics['goal_progress_28d'] ?? null) as GoalProgress | null
  const loadV3 = (capMetrics['load_v3'] ?? {}) as Record<string, unknown>
  const seasonTag = typeof loadV3['season'] === 'string' ? loadV3['season'] : ''
  const capNotFound = capability.error instanceof ApiError && capability.error.status === 404

  const d = plan.data
  const version = (d?.strategy?.['strategy_version_number'] as string | undefined) ?? null
  const priorities =
    d?.goal_priorities && d.goal_priorities.length > 0
      ? d.goal_priorities
      : [...GOAL_ORDER]
  const rawWeights = d?.goal_weights ?? {}
  const sortedGoalWeights: Array<[string, number]> = priorities.map((key) => {
    const val =
      rawWeights[key] ??
      (key === 'fatLossMuscle' ? rawWeights['fatLoss'] : undefined) ??
      (key === 'fatLoss' ? rawWeights['fatLossMuscle'] : undefined) ??
      0
    return [key, Number(val)]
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
            className="hs-btn hs-btn-primary"
            onClick={() => roll.mutate()}
            disabled={roll.isPending}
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

      {/* 1. 五项长期目标进展（替换原实时客观体能与肌群状态） */}
      <Section
        title="五项长期目标进展"
        hint="以本地 Garmin 实测与负荷模型按近 28 天滚动窗口计算（对比前 28 天基线 · 含当季动态权重）"
        right={
          cap ? (
            <div className="flex flex-wrap items-center gap-1.5">
              {seasonTag && <Chip tone="accent">当季 {seasonTag}</Chip>}
              <Chip tone="neutral">
                更新于 {new Date(cap.assessed_at).toLocaleDateString('zh-CN')}
              </Chip>
            </div>
          ) : undefined
        }
      >
        {capability.isLoading && <div className="hs-skeleton h-24" />}
        {capability.error && !capNotFound && (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
            读取长期目标进展失败：[{(capability.error as ApiError).code}] {(capability.error as ApiError).message}
          </p>
        )}
        {!capability.isLoading && goalProgress28d ? (
          <GoalProgressGrid goals={goalProgress28d} compact />
        ) : (
          !capability.isLoading && (
            <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
              暂无近 28 天实测目标进展，点击右上角「制定 / 滚动更新 12 周计划」将按最新 Garmin 数据计算。
            </p>
          )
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
              每周 4–5 练（按季节配比 + 2 练 1 休错峰 · 力量组间 90–120s 控心率 &lt;110 bpm · 19:30 前完成） · 每次 40–60 min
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
          <Section title="目标资源权重" hint="与五项长期目标严格顺序一致，按当季动态权重分配每周心肺 / 力量减脂增肌 / 柔韧占比">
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
            hint="W1–W2 生成精细日课表，W3–W12 宏观大纲 + W13 过渡休整周；可同时展开多周对比，拖动卡片同周内换位并确认或同步佳明"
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
                    const open = openWeeks.includes(w.week_start)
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
                          onClick={() => toggleWeek(w.week_start)}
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

      <AutoBenchmarkCard />
    </Page>
  )
}

const DERIVED_LABELS: Array<{ key: string; label: string }> = [
  { key: 'lthr_bpm', label: '乳酸阈值心率 (LTHR)' },
  { key: 'lt_pace_sec_per_km', label: '乳酸阈值配速' },
  { key: 'vo2max_field', label: '有氧跑力 (VO2max)' },
  { key: 'cooper_12min_m', label: '12min Cooper 跑距' },
  { key: 'pushups_reps', label: '标准俯卧撑单组力竭' },
  { key: 'plank_sec', label: '俯卧平板支撑时长' },
  { key: 'dead_hang_sec', label: '单杠静止悬吊时长' },
  { key: 'pullup_stage', label: '居家引体四阶阶段' },
  { key: 'flexibility_sessions_4w', label: '近 4 周柔韧拉伸频次' },
  { key: 'flexibility_min_weekly', label: '周均柔韧拉伸时长' },
]

const GRADE_MAP: Record<string, { label: string; tone: 'p4' | 'p3' | 'p2' | 'p1' | 'neutral' }> = {
  excellent: { label: '优秀', tone: 'p4' },
  good: { label: '良好', tone: 'p3' },
  fair: { label: '达标', tone: 'p2' },
  below_target: { label: '待提升', tone: 'p1' },
}

const SOURCE_MAP: Record<string, { label: string; tone: 'p4' | 'p3' | 'p2' | 'neutral' }> = {
  auto_derived: { label: '训练自动推导', tone: 'p4' },
  historical_record: { label: '历史实测', tone: 'p3' },
  profile_config: { label: '档案基线', tone: 'neutral' },
  missing: { label: '待测定', tone: 'p2' },
}

interface RecommendedTest {
  test_key: string
  category: string
  name: string
  sport: string
  duration_min: number
  target_metrics: string[]
  reason: string
  protocol_steps: string[]
}

interface DerivedEntry {
  value: number | null
  unit: string
  test_date: string | null
  source: string
  derived_from: string
  stale: boolean
}

function fmtBenchmarkVal(key: string, val: number | null, unit: string): string {
  if (val == null) return '暂无数据'
  if (key === 'lt_pace_sec_per_km') {
    const m = Math.floor(val / 60)
    const s = Math.round(val % 60)
    return `${m}'${String(s).padStart(2, '0')}"/km`
  }
  if (key === 'pullup_stage') return `Stage ${Math.round(val)}`
  return `${val}${unit ? ` ${unit}` : ''}`
}

function AutoBenchmarkCard() {
  const qc = useQueryClient()
  const [schedMsg, setSchedMsg] = useState<string | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const bmQ = useQuery<BenchmarkListResponse, ApiError>({
    queryKey: ['coachBenchmarks'],
    queryFn: () => api.get<BenchmarkListResponse>('/api/coach/benchmarks'),
  })

  const scheduleMut = useMutation<BenchmarkScheduleTestResponse, ApiError, string>({
    mutationFn: (testKey: string) =>
      api.post<BenchmarkScheduleTestResponse>('/api/coach/benchmarks/schedule-test', {
        test_key: testKey,
      }),
    onSettled: () => setBusyKey(null),
    onSuccess: (res) => {
      setSchedMsg(res.message)
      void qc.invalidateQueries({ queryKey: ['weeklyPlan'] })
      void qc.invalidateQueries({ queryKey: ['plan12w'] })
      void qc.invalidateQueries({ queryKey: ['plan12w', 'week'] })
    },
    onError: (e) => setSchedMsg(`安排失败：[${e.code}] ${e.message}`),
  })

  const evalData = (bmQ.data?.evaluation ?? {}) as Record<string, unknown>
  const autoDerived = (bmQ.data?.auto_derived ?? {}) as Record<string, DerivedEntry>
  const recTests = (bmQ.data?.recommended_tests ?? []) as unknown as RecommendedTest[]
  const aeroEval = (evalData['aerobic'] ?? {}) as Record<string, unknown>
  const meEval = (evalData['muscular_endurance'] ?? {}) as Record<string, unknown>
  const flexEval = (evalData['flexibility'] ?? {}) as Record<string, unknown>
  const aeroGrade = GRADE_MAP[String(aeroEval['grade'] ?? '')]
  const flexGrade = GRADE_MAP[String(flexEval['grade'] ?? '')]
  const meTier = typeof meEval['composite_tier'] === 'number' ? Number(meEval['composite_tier']) : null

  return (
    <Section
      title="自动客观基准与测试训练项目"
      hint="已取消手动录入，全部客观基准直接从既往 Garmin 运动数据自动推导；无法推导或过期项自动生成测试课并支持排入本周计划"
      right={
        <div className="flex flex-wrap gap-1.5">
          {aeroGrade && <Chip tone={aeroGrade.tone}>有氧 {aeroGrade.label}</Chip>}
          {meTier != null && <Chip tone="p3">肌耐力均分 {meTier.toFixed(1)}/4</Chip>}
          {flexGrade && <Chip tone={flexGrade.tone}>柔韧 {flexGrade.label}</Chip>}
        </div>
      }
    >
      {bmQ.isLoading && <div className="hs-skeleton h-28" />}

      {bmQ.data && (
        <div className="space-y-4">
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
            {DERIVED_LABELS.map(({ key, label }) => {
              const info = autoDerived[key]
              const src = SOURCE_MAP[info?.source ?? 'missing'] ?? SOURCE_MAP.missing
              return (
                <div
                  key={key}
                  className="rounded-[var(--hs-r-sm)] border p-2.5"
                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-3)' }}>
                      {label}
                    </span>
                    <Chip tone={src.tone}>{src.label}</Chip>
                  </div>
                  <div
                    className="mt-1 text-[var(--hs-fs-h3)] font-bold tabular-nums"
                    style={{ color: info?.value != null ? 'var(--hs-ink)' : 'var(--hs-ink-4)' }}
                  >
                    {fmtBenchmarkVal(key, info?.value ?? null, info?.unit ?? '')}
                  </div>
                  <div className="mt-1 text-[11px] leading-snug" style={{ color: 'var(--hs-ink-4)' }}>
                    {info?.test_date ? `${info.test_date} · ` : ''}
                    {info?.derived_from || '等待实测触发推导'}
                  </div>
                </div>
              )
            })}
          </div>

          {schedMsg && (
            <div
              className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-small)] font-medium"
              style={{ borderColor: 'var(--hs-p4)', background: 'var(--hs-p4-soft)', color: 'var(--hs-p4)' }}
            >
              {schedMsg}
            </div>
          )}

          <div>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
                待测定项目推荐测试训练课
              </span>
              {recTests.length === 0 ? (
                <Chip tone="p4">全部核心客观基准已由既往训练自动推导就绪</Chip>
              ) : (
                <Chip tone="p2">共 {recTests.length} 项待测定（第 4/8/12 评估周已自动标注，也可立即排入本周）</Chip>
              )}
            </div>

            {recTests.length > 0 && (
              <div className="grid gap-3 md:grid-cols-2">
                {recTests.map((t) => (
                  <div
                    key={t.test_key}
                    className="flex flex-col justify-between rounded-[var(--hs-r-sm)] border p-3"
                    style={{ borderColor: 'var(--hs-border-strong)', background: 'var(--hs-surface)' }}
                  >
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <SportIcon sport={t.sport} size={18} />
                        <span className="text-[var(--hs-fs-body)] font-bold" style={{ color: 'var(--hs-ink)' }}>
                          {t.name}
                        </span>
                        <Chip tone="accent">{t.duration_min} min</Chip>
                      </div>
                      <p className="mt-1.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>
                        触发原因：{t.reason}
                      </p>
                      <ol className="mt-2 list-inside list-decimal space-y-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
                        {(t.protocol_steps ?? []).map((st, idx) => (
                          <li key={idx}>{st}</li>
                        ))}
                      </ol>
                    </div>
                    <div className="mt-3 flex items-center justify-end">
                      <button
                        type="button"
                        className="hs-btn hs-btn-primary"
                        disabled={busyKey !== null}
                        onClick={() => {
                          setBusyKey(t.test_key)
                          scheduleMut.mutate(t.test_key)
                        }}
                      >
                        {busyKey === t.test_key ? '安排中…' : '一键安排到本周计划'}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </Section>
  )
}

/** 展开区：读取该周周计划，支持同周内卡片拖动换位、处方查看、直接确认与同步佳明课程库 */
function WeekDays({ weekStart }: { weekStart: string }) {
  const qc = useQueryClient()
  const [days, setDays] = useState<WeekPlanDay[] | null>(null)
  const [expandedDay, setExpandedDay] = useState<string | null>(null)
  const [dragFrom, setDragFrom] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState<string | null>(null)
  const [busy, setBusy] = useState<'save' | 'confirm' | 'garmin' | null>(null)
  const [msg, setMsg] = useState<{ text: string; isError?: boolean } | null>(null)
  const [syncResult, setSyncResult] = useState<WeeklySyncGarminResponse | null>(null)

  const q = useQuery<WeeklyPlan, ApiError>({
    queryKey: ['plan12w', 'week', weekStart],
    queryFn: () => api.get<WeeklyPlan>(`/api/plan/weekly/${weekStart}`),
    retry: false,
  })

  useEffect(() => {
    if (q.data) {
      setDays((q.data.days ?? []).map((item) => ({ ...item })))
    }
  }, [q.data])

  const reloadWeek = () => {
    void qc.invalidateQueries({ queryKey: ['plan12w', 'week', weekStart] })
    void qc.invalidateQueries({ queryKey: ['weeklyPlan'] })
  }

  const saveDraft = useMutation<WeeklyPlan, ApiError, WeekPlanDay[]>({
    mutationFn: (next) =>
      api.put<WeeklyPlan>(`/api/plan/weekly/${weekStart}`, {
        week_start: weekStart,
        days: next,
        status: 'draft',
        version: q.data?.version ?? 1,
      }),
    onSettled: () => setBusy(null),
    onSuccess: () => {
      setMsg({ text: '调整已保存为草稿（未覆盖最终计划）' })
      reloadWeek()
    },
    onError: (e) => {
      setMsg({ text: `保存草稿失败：[${e.code}] ${e.message}`, isError: true })
      reloadWeek()
    },
  })

  const confirm = useMutation<WeeklyPlan, ApiError>({
    mutationFn: () => api.post<WeeklyPlan>(`/api/plan/weekly/${weekStart}/confirm`, {}),
    onSettled: () => setBusy(null),
    onSuccess: () => {
      setMsg({ text: '已保存为最终周计划' })
      reloadWeek()
    },
    onError: (e) => setMsg({ text: `确认失败：[${e.code}] ${e.message}`, isError: true }),
  })

  const syncGarmin = useMutation<WeeklySyncGarminResponse, ApiError>({
    mutationFn: () => api.post<WeeklySyncGarminResponse>(`/api/plan/weekly/${weekStart}/sync-garmin`, {}),
    onSettled: () => setBusy(null),
    onSuccess: (res) => {
      setSyncResult(res)
      setMsg({
        text: `佳明课程库同步完成：本次写入 ${res.synced_count} 节课程（仅放入佳明课程库，不排手表日历、不删除旧课程）`,
      })
      reloadWeek()
    },
    onError: (e) => setMsg({ text: `同步佳明课程库失败：[${e.code}] ${e.message}`, isError: true }),
  })

  /** 同周内拖动互换：仅互换 session（同步更新 session.date），不互换夜班日历标记 */
  const swap = (fromDate: string, toDate: string) => {
    if (!days || fromDate === toDate || !days.some((item) => item.date === fromDate)) return
    const next = days.map((item) => {
      if (item.date !== fromDate && item.date !== toDate) return item
      const other = days.find((x) => x.date === (item.date === fromDate ? toDate : fromDate))
      const sess = other?.session ? { ...other.session, date: item.date } : null
      return { ...item, session: sess }
    })
    setDays(next)
    setBusy('save')
    saveDraft.mutate(next)
  }

  if (q.isLoading && !days) return <div className="hs-skeleton h-20" />

  if (q.error && !days) {
    const notFound = q.error instanceof ApiError && q.error.status === 404
    return (
      <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
        {notFound
          ? '该周属于远期宏观规划（目前先精细排定 W1–W2 日课表，随每周滚动自动展开）。'
          : `读取失败：[${q.error.code}] ${q.error.message}`}
      </p>
    )
  }

  const weekDays = days ?? []
  const picked = weekDays.find((d) => d.date === expandedDay)?.session as FullSession | undefined
  const status = q.data?.status ?? 'draft'
  const isBusy = busy !== null

  return (
    <div className="space-y-2.5">
      <div className="overflow-x-auto pb-1">
        <div className="min-w-[720px]">
          <WeekHeader days={weekDays} />

          <div
            className="mt-2 grid items-stretch"
            style={{
              gridTemplateColumns: 'repeat(7, minmax(0, 1fr))',
              gap: 'var(--hs-gap-sm)',
            }}
          >
            {weekDays.map((day) => (
              <DayCard
                key={day.date}
                day={day}
                card={q.data?.cards?.[day.date]}
                isOpen={expandedDay === day.date}
                isDragging={dragFrom === day.date}
                isDragOver={dragOver === day.date}
                hasDragSource={Boolean(dragFrom) && dragFrom !== day.date}
                onDragStart={setDragFrom}
                onDragEnd={() => {
                  setDragFrom(null)
                  setDragOver(null)
                }}
                onDragOver={setDragOver}
                onDragLeave={(date) => setDragOver((cur) => (cur === date ? null : cur))}
                onDrop={(from, to) => {
                  setDragOver(null)
                  setDragFrom(null)
                  if (dragFrom && from !== to && weekDays.some((x) => x.date === from)) {
                    swap(from, to)
                  }
                }}
                onClick={(date) => setExpandedDay((cur) => (cur === date ? null : date))}
              />
            ))}

            {picked && (
              <div
                className="rounded-[var(--hs-r-sm)] border p-3 text-[var(--hs-fs-small)]"
                style={{
                  gridColumn: '1 / -1',
                  borderColor: 'var(--hs-accent)',
                  background: 'var(--hs-accent-soft)',
                }}
              >
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="font-bold" style={{ color: 'var(--hs-accent-ink)' }}>
                    {picked.name} · 结构化处方明细
                  </span>
                  <button
                    type="button"
                    className="rounded border px-2 py-0.5 text-[var(--hs-fs-micro)] font-semibold"
                    style={{
                      borderColor: 'var(--hs-border-strong)',
                      background: 'var(--hs-surface)',
                      color: 'var(--hs-ink-2)',
                    }}
                    onClick={() => setExpandedDay(null)}
                  >
                    收起
                  </button>
                </div>
                <SessionPrescription s={picked} />
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 本周局部操作条：仅保留确认与同步佳明（无 AI 评估、无撤销） */}
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--hs-r-sm)] border px-3 py-2"
        style={{
          borderColor: msg?.isError ? 'var(--hs-p1)' : 'var(--hs-border)',
          background: msg?.isError ? 'var(--hs-p1-soft)' : 'var(--hs-surface-2)',
        }}
      >
        <div className="flex flex-wrap items-center gap-2">
          {q.data && (
            <Chip tone={status === 'confirmed' ? 'p4' : 'neutral'}>
              {STATUS_LABEL[status] ?? status} · v{q.data.version}
            </Chip>
          )}
          <span
            className="text-[var(--hs-fs-micro)]"
            style={{ color: msg?.isError ? 'var(--hs-p1)' : 'var(--hs-ink-3)' }}
          >
            {msg?.text ?? '拖动同周内卡片可互换位置并自动存草稿'}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="hs-btn hs-btn-primary"
            disabled={isBusy || status === 'confirmed' || weekDays.length === 0}
            onClick={() => {
              setBusy('confirm')
              confirm.mutate()
            }}
          >
            {busy === 'confirm' ? '保存中…' : status === 'confirmed' ? '已保存为最终计划' : '保存为最终计划'}
          </button>
          <button
            type="button"
            className="hs-btn"
            disabled={isBusy || weekDays.length === 0}
            onClick={() => {
              setBusy('garmin')
              syncGarmin.mutate()
            }}
            title="将本周课表同步至佳明课程库（不排手表日历，不删除旧课程）"
          >
            {busy === 'garmin' ? '同步中…' : '同步本周至佳明课程库'}
          </button>
        </div>
      </div>

      {syncResult && (
        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5 text-[var(--hs-fs-micro)]"
          style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
        >
          <div className="mb-1.5 font-semibold" style={{ color: 'var(--hs-ink)' }}>
            佳明课程库同步明细（共写入 {syncResult.synced_count} 节 · 不排手表日历、不删旧课程）
          </div>
          <div className="flex flex-wrap gap-1.5" style={{ color: 'var(--hs-ink-2)' }}>
            {(syncResult.items ?? []).map((it) => (
              <span
                key={`${it.date}-${it.session_id ?? 'x'}`}
                className="rounded border px-2 py-0.5"
                style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)' }}
              >
                {it.date.slice(5)} {it.name ?? '—'} · {it.status}
                {it.garmin_workout_id ? ` #${it.garmin_workout_id}` : ''}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
