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
  Plan12WeekItem,
  Plan12WeekScheduleUpdateRequest,
  PlanConflict,
  WeekPlanDay,
  WeeklyPlan,
  WeeklySyncGarminResponse,
} from '../api/types'
import { DayCard, type ConflictMark } from '../components/plan/weekly/DayCard'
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
  const [noNightWeeks, setNoNightWeeks] = useState<string[]>([])
  const [confirmedScheduleWeeks, setConfirmedScheduleWeeks] = useState<string[]>([])
  const [nightInit, setNightInit] = useState(false)
  const [showNewCycleModal, setShowNewCycleModal] = useState(false)
  const [unlockScheduleTarget, setUnlockScheduleTarget] = useState<{
    weekStart: string
    label: string
  } | null>(null)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)

  const toggleWeek = (ws: string) =>
    setOpenWeeks((prev) => (prev.includes(ws) ? prev.filter((x) => x !== ws) : [...prev, ws]))

  const threeWeekDates = useMemo(
    () => Array.from({ length: 21 }, (_, i) => addDays(currentMonday, i)),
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
    if (!nightInit && plan.data) {
      setNightShifts(plan.data.night_shift_days ?? [])
      setNoNightWeeks(plan.data.no_night_shift_weeks ?? [])
      setConfirmedScheduleWeeks(plan.data.confirmed_schedule_weeks ?? [])
      setNightInit(true)
    }
  }, [nightInit, plan.data])

  const saveSchedule = useMutation<
    Plan12Week,
    ApiError,
    {
      payload: Plan12WeekScheduleUpdateRequest
      notice?: string
    }
  >({
    mutationFn: ({ payload }) =>
      api.put<Plan12Week>('/api/reports/plan12w/night-shifts', payload),
    onSuccess: (res, vars) => {
      qc.setQueryData(['plan12w'], res)
      setNightShifts(res.night_shift_days ?? [])
      setNoNightWeeks(res.no_night_shift_weeks ?? [])
      setConfirmedScheduleWeeks(res.confirmed_schedule_weeks ?? [])
      if (vars.notice) {
        setStatusMsg(vars.notice)
      }
    },
    onError: (e) => {
      setStatusMsg(`保存夜班排班失败：[${e.code}] ${e.message}`)
    },
  })

  const roll = useMutation<Plan12Week, ApiError, boolean>({
    mutationFn: (forceNewCycle: boolean) => {
      const body: Plan12WeekGenerateRequest = {
        start_date: currentMonday,
        night_shift_days: nightShifts,
        no_night_shift_weeks: noNightWeeks,
        confirmed_schedule_weeks: confirmedScheduleWeeks,
        force_new_cycle: forceNewCycle,
        roll_from_previous: true,
        use_llm: false,
      }
      return api.post<Plan12Week>('/api/reports/plan12w/generate', body)
    },
    onSuccess: (res) => {
      setShowNewCycleModal(false)
      setOpenWeeks((prev) => (prev.includes(currentMonday) ? prev : [currentMonday, ...prev]))
      setNightShifts(res.night_shift_days ?? [])
      setNoNightWeeks(res.no_night_shift_weeks ?? [])
      setConfirmedScheduleWeeks(res.confirmed_schedule_weeks ?? [])
      setStatusMsg('已完成 12 周计划滚动更新（已保护已确认周计划；仅对已点击「确定」锁定夜班排班的周生成日课表）')
      void qc.invalidateQueries({ queryKey: ['plan12w'] })
      void qc.invalidateQueries({ queryKey: ['plan12w', 'week'] })
      void qc.invalidateQueries({ queryKey: ['weeklyPlan'] })
      void qc.invalidateQueries({ queryKey: ['coachCapability'] })
    },
    onError: (e) => {
      setShowNewCycleModal(false)
      setStatusMsg(`滚动更新失败：[${e.code}] ${e.message}`)
    },
  })

  const toggleNightShift = (d: string) => {
    const ws = mondayOf(d)
    if (confirmedScheduleWeeks.includes(ws)) return
    const nextNights = nightShifts.includes(d)
      ? nightShifts.filter((x) => x !== d)
      : [...nightShifts, d].sort()
    const nextNoWeeks = nextNights.includes(d)
      ? noNightWeeks.filter((w) => w !== ws)
      : noNightWeeks
    setNightShifts(nextNights)
    setNoNightWeeks(nextNoWeeks)
    saveSchedule.mutate({
      payload: {
        anchor_date: currentMonday,
        night_shift_days: nextNights,
        no_night_shift_weeks: nextNoWeeks,
        confirmed_schedule_weeks: confirmedScheduleWeeks,
      },
    })
  }

  const toggleNoNightWeek = (ws: string) => {
    if (confirmedScheduleWeeks.includes(ws)) return
    const wEnd = addDays(ws, 6)
    const adding = !noNightWeeks.includes(ws)
    const nextNoWeeks = adding
      ? [...noNightWeeks, ws].sort()
      : noNightWeeks.filter((x) => x !== ws)
    const nextNights = adding
      ? nightShifts.filter((d) => d < ws || d > wEnd)
      : nightShifts
    setNoNightWeeks(nextNoWeeks)
    setNightShifts(nextNights)
    saveSchedule.mutate({
      payload: {
        anchor_date: currentMonday,
        night_shift_days: nextNights,
        no_night_shift_weeks: nextNoWeeks,
        confirmed_schedule_weeks: confirmedScheduleWeeks,
      },
    })
  }

  const confirmScheduleWeek = (ws: string, label: string) => {
    const nextConfirmed = confirmedScheduleWeeks.includes(ws)
      ? confirmedScheduleWeeks
      : [...confirmedScheduleWeeks, ws].sort()
    setConfirmedScheduleWeeks(nextConfirmed)
    saveSchedule.mutate({
      payload: {
        anchor_date: currentMonday,
        night_shift_days: nightShifts,
        no_night_shift_weeks: noNightWeeks,
        confirmed_schedule_weeks: nextConfirmed,
      },
      notice: `已确定并锁定 ${label}（${ws}）夜班排班，周一 00:00 自动滚动与手动滚动更新均将生效`,
    })
  }

  const unlockScheduleWeek = (ws: string, label: string) => {
    const nextConfirmed = confirmedScheduleWeeks.filter((w) => w !== ws)
    setConfirmedScheduleWeeks(nextConfirmed)
    setUnlockScheduleTarget(null)
    saveSchedule.mutate({
      payload: {
        anchor_date: currentMonday,
        night_shift_days: nightShifts,
        no_night_shift_weeks: noNightWeeks,
        confirmed_schedule_weeks: nextConfirmed,
      },
      notice: `已解锁 ${label}（${ws}）夜班排班，修改完成后请重新点击「确定」锁定`,
    })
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
  const nightWeeks = [
    threeWeekDates.slice(0, 7),
    threeWeekDates.slice(7, 14),
    threeWeekDates.slice(14, 21),
  ]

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
          {d && (
            <button
              type="button"
              className="hs-btn"
              onClick={() => setShowNewCycleModal(true)}
              disabled={roll.isPending}
            >
              开启新一轮 12 周
            </button>
          )}
          <button
            className="hs-btn hs-btn-primary"
            onClick={() => roll.mutate(false)}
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
        hint="不区分工作日与周末，训练日按夜班分布均匀错峰；勾选后自动静默保存，点击每周「确定」锁定后，周一 00:00 将自动生成上周周报并滚动生成本周与下周课表"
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
            <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[var(--hs-fs-micro)]">
              <span className="font-semibold" style={{ color: 'var(--hs-ink-3)' }}>
                未来两周夜班滚动勾选（始终列出本周 + 未来两周共 3 周；勾选后点击「确定」锁定，未锁定的周暂不自动出日课表）：
              </span>
              <span style={{ color: 'var(--hs-ink-4)' }}>
                {saveSchedule.isPending ? '保存排班中… · ' : ''}
                已选 {nightShifts.length} 个夜班日
              </span>
            </div>
            <div className="overflow-x-auto">
              <div className="min-w-[920px] space-y-2">
                {nightWeeks.map((weekDates, wIdx) => {
                  const ws = weekDates[0] ?? currentMonday
                  const wEnd = weekDates[6] ?? addDays(ws, 6)
                  const weekMeta = (d?.weeks ?? []).find((item) => item.week_start === ws)
                  const weekLabel = weekMeta
                    ? `W${weekMeta.week_index}`
                    : wIdx === 0
                      ? '本周'
                      : wIdx === 1
                        ? '下周'
                        : '下下周'
                  const weekNights = nightShifts.filter((dt) => dt >= ws && dt <= wEnd).length
                  const isNoNight = noNightWeeks.includes(ws)
                  const declared = weekNights > 0 || isNoNight
                  const isLocked = declared && confirmedScheduleWeeks.includes(ws)
                  return (
                    <div
                      key={ws}
                      className="grid grid-cols-[120px_repeat(7,minmax(0,1fr))_128px_88px] items-center gap-1.5"
                    >
                      <span
                        className="whitespace-nowrap text-[var(--hs-fs-micro)] font-semibold tabular-nums"
                        style={{ color: isLocked ? 'var(--hs-p4)' : 'var(--hs-ink-3)' }}
                      >
                        {weekLabel}（{ws.slice(5)}）
                      </span>
                      {weekDates.map((dt, dIdx) => {
                        const active = nightShifts.includes(dt)
                        const wd = WEEKDAYS[dIdx] ?? ''
                        return (
                          <button
                            key={dt}
                            type="button"
                            disabled={isLocked}
                            onClick={() => toggleNightShift(dt)}
                            className="flex h-9 items-center justify-center whitespace-nowrap rounded-[var(--hs-r-sm)] border px-2 text-center text-[var(--hs-fs-micro)] tabular-nums transition disabled:cursor-not-allowed disabled:opacity-75"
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
                      <button
                        type="button"
                        disabled={isLocked}
                        onClick={() => toggleNoNightWeek(ws)}
                        className="flex h-9 items-center justify-center whitespace-nowrap rounded-[var(--hs-r-sm)] border px-2 text-[var(--hs-fs-micro)] transition disabled:cursor-not-allowed disabled:opacity-75"
                        style={{
                          borderColor: isNoNight
                            ? 'var(--hs-p4)'
                            : declared
                              ? 'var(--hs-border)'
                              : 'var(--hs-p2)',
                          background: isNoNight ? 'var(--hs-p4-soft)' : 'var(--hs-surface)',
                          color: isNoNight
                            ? 'var(--hs-p4)'
                            : declared
                              ? 'var(--hs-ink-3)'
                              : 'var(--hs-p2)',
                          fontWeight: isNoNight ? 700 : 500,
                        }}
                      >
                        {isNoNight
                          ? '✓ 本周无夜班'
                          : weekNights > 0
                            ? `已勾 ${weekNights} 夜`
                            : '本周无夜班'}
                      </button>
                      {isLocked ? (
                        <button
                          type="button"
                          onClick={() =>
                            setUnlockScheduleTarget({ weekStart: ws, label: weekLabel })
                          }
                          disabled={saveSchedule.isPending}
                          className="flex h-9 items-center justify-center whitespace-nowrap rounded-[var(--hs-r-sm)] border px-2 text-[var(--hs-fs-micro)] font-semibold transition"
                          style={{
                            borderColor: 'var(--hs-border)',
                            background: 'var(--hs-surface-2)',
                            color: 'var(--hs-ink-2)',
                          }}
                        >
                          修改
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={!declared || saveSchedule.isPending}
                          title={
                            declared
                              ? '点击锁定该周夜班排班，允许参与自动滚动排课'
                              : '请先勾选夜班日或点击「本周无夜班」'
                          }
                          onClick={() => confirmScheduleWeek(ws, weekLabel)}
                          className="flex h-9 items-center justify-center whitespace-nowrap rounded-[var(--hs-r-sm)] border px-2 text-[var(--hs-fs-micro)] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50"
                          style={{
                            borderColor: declared ? 'var(--hs-accent)' : 'var(--hs-border)',
                            background: declared ? 'var(--hs-accent)' : 'var(--hs-surface)',
                            color: declared ? '#fff' : 'var(--hs-ink-4)',
                          }}
                        >
                          确定
                        </button>
                      )}
                    </div>
                  )
                })}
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
                              <WeekDays
                                weekStart={w.week_start}
                                weekMeta={w}
                                nightShifts={nightShifts}
                                noNightWeeks={noNightWeeks}
                                confirmedScheduleWeeks={confirmedScheduleWeeks}
                              />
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

      {showNewCycleModal && (
        <ConfirmDialog
          title="开启新一轮 12+1 周计划"
          body={`确定从本周（${currentMonday}）起重新开始新的 12+1 周训练周期吗？当前进行中的周期进度将从 W1 基础期重新计算，但已保存为最终计划的单周课表不会被删除。`}
          confirmText="确认开启新周期"
          busy={roll.isPending}
          onCancel={() => setShowNewCycleModal(false)}
          onConfirm={() => roll.mutate(true)}
        />
      )}

      {unlockScheduleTarget && (
        <ConfirmDialog
          title={`修改 ${unlockScheduleTarget.label} 夜班排班`}
          body={`确定要解锁修改 ${unlockScheduleTarget.label}（${unlockScheduleTarget.weekStart}）的夜班排班吗？解锁后在重新点击「确定」锁定前，该周将暂不参与自动滚动排课；已保存为最终版的周课表不会被覆盖。`}
          confirmText="确认解锁修改"
          busy={saveSchedule.isPending}
          onCancel={() => setUnlockScheduleTarget(null)}
          onConfirm={() =>
            unlockScheduleWeek(unlockScheduleTarget.weekStart, unlockScheduleTarget.label)
          }
        />
      )}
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

function ConfirmDialog({
  title,
  body,
  confirmText,
  busy = false,
  onCancel,
  onConfirm,
}: {
  title: string
  body: string
  confirmText: string
  busy?: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      role="dialog"
      aria-modal="true"
    >
      <div
        className="w-full max-w-md rounded-[var(--hs-r)] border p-5 shadow-xl"
        style={{ borderColor: 'var(--hs-border-strong)', background: 'var(--hs-surface)' }}
      >
        <h3 className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>
          {title}
        </h3>
        <p className="mt-2 text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
          {body}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" className="hs-btn" onClick={onCancel} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className="hs-btn hs-btn-primary"
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? '处理中…' : confirmText}
          </button>
        </div>
      </div>
    </div>
  )
}

/** 展开区：读取该周周计划，支持同周卡片拖动、单日设休息、冲突实时警告、确认锁定、二次弹窗解锁、传导每日计划与同步佳明 */
function WeekDays({
  weekStart,
  weekMeta,
  nightShifts,
  noNightWeeks,
  confirmedScheduleWeeks,
}: {
  weekStart: string
  weekMeta: Plan12WeekItem
  nightShifts: string[]
  noNightWeeks: string[]
  confirmedScheduleWeeks: string[]
}) {
  const qc = useQueryClient()
  const [days, setDays] = useState<WeekPlanDay[] | null>(null)
  const [expandedDay, setExpandedDay] = useState<string | null>(null)
  const [dragFrom, setDragFrom] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState<string | null>(null)
  const [busy, setBusy] = useState<'save' | 'confirm' | 'unlock' | 'garmin' | 'gen' | null>(null)
  const [showUnlockModal, setShowUnlockModal] = useState(false)
  const [msg, setMsg] = useState<{ text: string; isError?: boolean } | null>(null)
  const [syncResult, setSyncResult] = useState<WeeklySyncGarminResponse | null>(null)

  const weekEnd = addDays(weekStart, 6)
  const weekNightDates = useMemo(
    () => nightShifts.filter((dt) => dt >= weekStart && dt <= weekEnd),
    [nightShifts, weekStart, weekEnd],
  )
  const hasNoNight = noNightWeeks.includes(weekStart)
  const isDeclared = weekNightDates.length > 0 || hasNoNight
  const isScheduleConfirmed = isDeclared && confirmedScheduleWeeks.includes(weekStart)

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

  const reloadDailyPropagation = () => {
    reloadWeek()
    void qc.invalidateQueries({ queryKey: ['plan12w'] })
    void qc.invalidateQueries({ queryKey: ['dailyProposal'] })
    void qc.invalidateQueries({ queryKey: ['report', 'daily'] })
  }

  const generateWeek = useMutation<WeeklyPlan, ApiError>({
    mutationFn: () =>
      api.post<WeeklyPlan>(`/api/plan/weekly/${weekStart}/generate`, {
        night_shift_days: weekNightDates,
        no_night_shift: hasNoNight,
      }),
    onSettled: () => setBusy(null),
    onSuccess: () => {
      setMsg({ text: '已按蓝图确定性引擎生成本周 7 天课表草稿' })
      reloadWeek()
    },
    onError: (e) => setMsg({ text: `生成失败：[${e.code}] ${e.message}`, isError: true }),
  })

  const saveDraft = useMutation<WeeklyPlan, ApiError, WeekPlanDay[]>({
    mutationFn: (next) =>
      api.put<WeeklyPlan>(`/api/plan/weekly/${weekStart}`, {
        week_start: weekStart,
        days: next,
        status: 'draft',
        version: q.data?.version ?? 1,
      }),
    onSettled: () => setBusy(null),
    onSuccess: (res) => {
      setMsg({
        text: res.has_hard_block
          ? '调整已保存草稿，但存在硬性安全冲突（红框标注），请调整后再保存为最终计划'
          : '调整已保存为草稿（尚未传导到每日计划，请确认后生效）',
        isError: Boolean(res.has_hard_block),
      })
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
    onSuccess: (res) => {
      setMsg({
        text: res.propagation_note || '已保存为最终周计划并传导至每日训练计划',
      })
      reloadDailyPropagation()
    },
    onError: (e) => setMsg({ text: `确认失败：[${e.code}] ${e.message}`, isError: true }),
  })

  const unlock = useMutation<WeeklyPlan, ApiError>({
    mutationFn: () => api.post<WeeklyPlan>(`/api/plan/weekly/${weekStart}/unlock`, {}),
    onSettled: () => setBusy(null),
    onSuccess: () => {
      setShowUnlockModal(false)
      setMsg({
        text: '已解锁为草稿编辑态（重新点击「保存为最终计划」前，每日计划仍按原最终版执行）',
      })
      reloadWeek()
    },
    onError: (e) => {
      setShowUnlockModal(false)
      setMsg({ text: `解锁失败：[${e.code}] ${e.message}`, isError: true })
    },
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
    if (q.data?.status === 'confirmed') return
    if (!days || fromDate === toDate || !days.some((item) => item.date === fromDate)) return
    const next = days.map((item) => {
      if (item.date !== fromDate && item.date !== toDate) return item
      const other = days.find((x) => x.date === (item.date === fromDate ? toDate : fromDate))
      const sess = other?.session ? { ...other.session, date: item.date } : null
      const orig = other?.original_session ? { ...other.original_session, date: item.date } : null
      return { ...item, session: sess, original_session: orig }
    })
    setDays(next)
    setBusy('save')
    saveDraft.mutate(next)
  }

  /** 单日轻量切换：设为休息日 / 恢复原课 */
  const toggleRest = (targetDate: string) => {
    if (q.data?.status === 'confirmed' || !days) return
    const next = days.map((item) => {
      if (item.date !== targetDate) return item
      if (item.session) {
        return {
          ...item,
          original_session: item.original_session ?? item.session,
          session: null,
          note: '已设为休息日（点击「恢复原课」可还原）',
        }
      }
      if (item.original_session) {
        return {
          ...item,
          session: { ...item.original_session, date: item.date },
          original_session: null,
          note: item.is_night_shift
            ? '夜班日（Day 0）：建议 19:30 前完成且单次 <=45min'
            : null,
        }
      }
      return item
    })
    setDays(next)
    setBusy('save')
    saveDraft.mutate(next)
  }

  if (q.isLoading && !days) return <div className="hs-skeleton h-20" />

  if (q.error && !days) {
    const notFound = q.error instanceof ApiError && q.error.status === 404
    if (!notFound) {
      return (
        <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
          读取失败：[{q.error.code}] {q.error.message}
        </p>
      )
    }
    return (
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--hs-r-sm)] border px-3 py-2.5 text-[var(--hs-fs-small)]"
        style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
      >
        <span style={{ color: 'var(--hs-ink-3)' }}>
          {isScheduleConfirmed
            ? '本周夜班排班已确定锁定，尚未生成 7 天日课表草稿。'
            : isDeclared
              ? '该周已勾选夜班排班，请先在上方点击「确定」锁定后再生成日课表。'
              : '该周尚未勾选夜班排班（请先在上方勾选夜班日或「本周无夜班」并点击「确定」锁定），暂不生成日课表。'}
        </span>
        {isScheduleConfirmed && (
          <button
            type="button"
            className="hs-btn hs-btn-primary"
            disabled={busy === 'gen'}
            onClick={() => {
              setBusy('gen')
              generateWeek.mutate()
            }}
          >
            {busy === 'gen' ? '生成中…' : '生成本周草稿'}
          </button>
        )}
      </div>
    )
  }

  const weekDays = days ?? []
  const picked = weekDays.find((d) => d.date === expandedDay)?.session as FullSession | undefined
  const status = q.data?.status ?? 'draft'
  const locked = status === 'confirmed'
  const isBusy = busy !== null
  const conflicts: PlanConflict[] = q.data?.conflicts ?? []
  const hasHardBlock = Boolean(q.data?.has_hard_block) || conflicts.some((c) => c.hard_block)

  const conflictMap: Record<string, ConflictMark> = {}
  for (const c of conflicts) {
    for (const dayIso of c.days ?? []) {
      const entry = conflictMap[dayIso] ?? { hard: false, kinds: new Set<string>() }
      if (c.hard_block) entry.hard = true
      if (c.kind) entry.kinds.add(c.kind)
      conflictMap[dayIso] = entry
    }
  }

  const totalMinutes = weekDays.reduce((sum, d) => sum + (d.session?.duration_min ?? 0), 0)
  const runCount = weekDays.filter(
    (d) => d.session && (d.session.sport === 'running' || d.session.sport === 'indoorCardio'),
  ).length
  const strengthCount = weekDays.filter((d) => d.session?.sport === 'strength').length
  const mobilityCount = weekDays.filter((d) => d.session?.sport === 'mobility').length
  const totalStrengthSets = weekDays.reduce(
    (sum, d) =>
      sum +
      (d.session?.sport === 'strength'
        ? (d.session.strength ?? []).reduce((s, x) => s + (x.sets || 0), 0)
        : 0),
    0,
  )

  return (
    <div className="space-y-2.5">
      {/* 本周量化汇总条 */}
      <div
        className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-[var(--hs-r-sm)] border px-3 py-1.5 text-[var(--hs-fs-micro)]"
        style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}
      >
        <span className="font-semibold">本周总时长：{totalMinutes} min</span>
        <span>
          有氧 {runCount} 节 · 力量 {strengthCount} 节{mobilityCount > 0 ? ` · 柔韧 ${mobilityCount} 节` : ''}
        </span>
        {totalStrengthSets > 0 && <span>力量总组数：{totalStrengthSets} 组</span>}
        <span>目标系数：{weekMeta.target_load_factor.toFixed(2)}×</span>
        {locked && <Chip tone="p4">已锁定为最终计划</Chip>}
      </div>

      {conflicts.length > 0 && (
        <div
          className="space-y-1 rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
          style={{
            borderColor: hasHardBlock ? 'var(--hs-p1)' : 'var(--hs-p2)',
            background: hasHardBlock ? 'var(--hs-p1-soft)' : 'var(--hs-p2-soft)',
            color: hasHardBlock ? 'var(--hs-p1)' : 'var(--hs-p2)',
          }}
        >
          {conflicts.map((c, idx) => (
            <div key={idx}>
              {c.hard_block ? '【硬阻断】' : '【提示】'}
              {c.message}
            </div>
          ))}
        </div>
      )}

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
                conflict={conflictMap[day.date]}
                locked={locked}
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
                onToggleRest={locked ? undefined : toggleRest}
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

      {/* 本周局部操作条：草稿确认锁定 / 二次弹窗解锁修改 / 同步佳明门禁 */}
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--hs-r-sm)] border px-3 py-2"
        style={{
          borderColor: msg?.isError ? 'var(--hs-p1)' : 'var(--hs-border)',
          background: msg?.isError ? 'var(--hs-p1-soft)' : 'var(--hs-surface-2)',
        }}
      >
        <div className="flex flex-wrap items-center gap-2">
          {q.data && (
            <Chip tone={locked ? 'p4' : 'neutral'}>
              {STATUS_LABEL[status] ?? status} · v{q.data.version}
            </Chip>
          )}
          <span
            className="text-[var(--hs-fs-micro)]"
            style={{ color: msg?.isError ? 'var(--hs-p1)' : 'var(--hs-ink-3)' }}
          >
            {msg?.text ??
              (locked
                ? '最终计划已锁定并同步传导到每日训练计划；如需调整请点「修改训练计划」'
                : '拖动同周内卡片可互换位置，或点击「设为休息日」调整；保存为最终计划后传导至每日训练')}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {locked ? (
            <button
              type="button"
              className="hs-btn"
              disabled={isBusy}
              onClick={() => setShowUnlockModal(true)}
            >
              {busy === 'unlock' ? '解锁中…' : '修改训练计划'}
            </button>
          ) : (
            <button
              type="button"
              className="hs-btn hs-btn-primary"
              disabled={isBusy || hasHardBlock || weekDays.length === 0}
              title={hasHardBlock ? '存在硬性安全冲突，请先调整课表' : '确认后锁定本周课表并传导至每日训练计划'}
              onClick={() => {
                setBusy('confirm')
                confirm.mutate()
              }}
            >
              {busy === 'confirm' ? '保存中…' : '保存为最终计划'}
            </button>
          )}
          <button
            type="button"
            className="hs-btn"
            disabled={isBusy || !locked || weekDays.length === 0}
            onClick={() => {
              setBusy('garmin')
              syncGarmin.mutate()
            }}
            title={
              locked
                ? '将本周课表同步至佳明课程库（不排手表日历，不删除旧课程）'
                : '请先点击「保存为最终计划」确认本周课表'
            }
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

      {showUnlockModal && (
        <ConfirmDialog
          title="确认修改本周训练计划？"
          body="解锁后本周课表将切回草稿编辑态，可重新拖拽换位或设为休息日；在重新点击「保存为最终计划」前，不会影响正在执行的每日训练计划。"
          confirmText="确认解锁修改"
          busy={busy === 'unlock'}
          onCancel={() => setShowUnlockModal(false)}
          onConfirm={() => {
            setBusy('unlock')
            unlock.mutate()
          }}
        />
      )}
    </div>
  )
}
