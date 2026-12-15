/** 周报页（三层展开：本周总结 / 训练与恢复 / 追溯）。 */
import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { StrategyChange, WeeklyReport } from '../../api/types'
import { addDays, mondayOf, todayISO } from '../../lib/date'
import { findLoadDay, toLoadDays } from '../../lib/loadSeries'
import { goalsOf, markedSet, num as numText, numOrNull, weeklyGenState } from '../../lib/reports'
import { invalidateReport, useLoadSeries, useRecoverySeries, useReportIndex, useWeekly } from '../../hooks/reportQueries'
import { useActionMutation } from '../../hooks/useActionMutation'
import { Appendix, Delta, Metric, Section, TierLabel } from '../../components/ui/layout'
import { Chip } from '../../components/ui/badges'
import type { PointDetail } from '../../components/ui/PointPopover'
import type { ChartPoint } from '../../components/ui/Chart'
import { PeriodLoadSection, PeriodRecoverySection, PeriodReportShell } from '../../components/reports/PeriodReportShell'
import { buildLoadPointDetail, GentleAlertList, GoalProgressGrid } from '../../components/reports/shared'

const CHANGE_TYPE_LABEL: Record<string, string> = { aiOptimize: 'AI 自动优化', manualRestore: '用户手动恢复' }
const WEEKLY_TIERS = [
  { id: 'wk-training', label: '训练' },
  { id: 'wk-recovery', label: '恢复' },
  { id: 'wk-goals', label: '目标' },
  { id: 'wk-exec', label: '执行' },
]

export default function WeeklyPage() {
  const qc = useQueryClient()
  const [weekStart, setWeekStart] = useState('')
  const [detail, setDetail] = useState<PointDetail | null>(null)
  const defaultWeek = useMemo(() => addDays(mondayOf(todayISO()), -7), [])
  const activeWeek = weekStart || defaultWeek
  const weekEnd = addDays(activeWeek, 6)

  const report = useWeekly(activeWeek)
  const index = useReportIndex('weekly')
  const gen = weeklyGenState(activeWeek)
  const series = useLoadSeries(activeWeek, weekEnd)
  const rec = useRecoverySeries(activeWeek, weekEnd)
  const [actionErr, setActionErr] = useState<string | null>(null)
  const generate = useActionMutation<WeeklyReport, string>({
    mutationFn: (targetWeek) => api.post(`/api/reports/weekly/generate?week_start=${targetWeek}`, {}),
    onSuccess: (res, targetWeek) => { setActionErr(null); invalidateReport(qc, 'weekly', res.week_start || targetWeek) },
    onError: (e) => setActionErr(`生成周报失败：[${e.code}] ${e.message}`),
  })

  const r = report.data
  const err = report.error as ApiError | null
  const notFound = err instanceof ApiError && err.status === 404
  const errorText = actionErr || (err && !notFound ? `[${err.code}] ${err.message}` : null)
  const review = (r?.review ?? {}) as Record<string, unknown>
  const load = (r?.load ?? {}) as Record<string, unknown>
  const recovery = (r?.recovery ?? {}) as Record<string, unknown>
  const planVs = (r?.plan_vs_actual ?? {}) as Record<string, unknown>
  const execution = (r?.execution ?? {}) as Record<string, unknown>
  const lifestyle = (r?.lifestyle ?? null) as Record<string, unknown> | null
  const goals = goalsOf(r)
  const changes = (r?.strategy_changes ?? []) as StrategyChange[]
  const deltaPrev = (recovery['delta_vs_prev_week'] ?? {}) as Record<string, number | null>
  const days = useMemo(() => toLoadDays(series.data), [series.data])
  const onPoint = (p: ChartPoint) => { const hit = findLoadDay(series.data?.days, p.date); if (hit) setDetail(buildLoadPointDetail(hit, 'weekly')) }

  const riskChips = [
    numOrNull(review['rest_days']) && { label: `休息 ${review['rest_days']} 天`, tone: 'p1' as const },
    numOrNull(review['reduce_days']) && { label: `降级 ${review['reduce_days']} 天`, tone: 'p2' as const },
    numOrNull(review['assessed_days']) && { label: `已评估 ${review['assessed_days']} 天`, tone: 'p4' as const },
  ].filter(Boolean) as { label: string; tone: 'p1' | 'p2' | 'p4' }[]

  const weightWeekly = lifestyle?.['weight_weekly'] as Record<string, unknown> | undefined
  const alcDays = numOrNull(lifestyle?.['alcohol_days']) ?? 0
  const spo2Days = numOrNull(lifestyle?.['spo2_below_80_days']) ?? 0
  const missingDays = (execution['missing_days'] as string[] | undefined) ?? []
  const sleepDelta = numOrNull(deltaPrev['sleep_avg_sec'])

  return (
    <PeriodReportShell
      title="周报"
      subtitle="每周一 08:00 回顾上一周"
      mode="weekly"
      value={activeWeek}
      onChange={setWeekStart}
      marked={markedSet(index.data?.items)}
      notice={gen.due ? undefined : `将于 ${gen.text} 生成`}
      errorText={errorText}
      isLoading={report.isLoading}
      showEmpty={notFound}
      emptyTitle="本期周报尚未生成"
      emptyText={gen.due ? '已过生成时点，可以立即生成这一周的周报。' : `该周的周报将于 ${gen.text} 自动生成；现在也可以手动生成。`}
      generating={generate.isPending}
      onGenerate={() => generate.mutate(activeWeek)}
      hasReport={Boolean(r)}
      tiers={WEEKLY_TIERS}
      detail={detail}
      onCloseDetail={() => setDetail(null)}
    >
      {r && (
        <>
          <TierLabel>顶部 · 本周总结</TierLabel>
          <Section>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Metric label="本周综合负荷" value={numOrNull(load['total_combined']) ?? 0} unit="分" hint={`${numOrNull(load['days_with_load']) ?? 0} 天有负荷`} />
              <Metric label="静息心率" value={numText(recovery['resting_heart_rate_avg'])} unit="bpm" delta={numOrNull(deltaPrev['resting_heart_rate_avg'])} goodDirection="down" />
              <Metric label="HRV" value={numText(recovery['hrv_avg'])} unit="ms" delta={numOrNull(deltaPrev['hrv_avg'])} goodDirection="up" />
              <Metric label="平均睡眠" value={numText(recovery['sleep_avg_hours'], 2)} unit="h" delta={sleepDelta != null ? Math.round((sleepDelta / 3600) * 10) / 10 : null} deltaUnit="h" goodDirection="up" />
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="hs-label">风险提示</span>
              {riskChips.length ? riskChips.map((c) => <Chip key={c.label} tone={c.tone}>{c.label}</Chip>) : <span className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本周无风险等级记录</span>}
            </div>
            <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
              本周共 {numOrNull(review['days_with_data']) ?? 0} 天有数据，完成计划训练 {numOrNull(planVs['created_sessions']) ?? 0} 节（计划 {numOrNull(planVs['planned_sessions']) ?? 0} 节）；夜班 {((planVs['night_shift_days'] as string[]) ?? []).length} 天。
            </p>
          </Section>

          <TierLabel>中部 · 训练与恢复</TierLabel>
          <PeriodLoadSection
            id="wk-training"
            title="实际训练与专项负荷"
            hint="点击数据点查看当日明细"
            bySport={(load['by_sport'] as Record<string, number>) ?? {}}
            emptySportText="本周无分类型负荷记录"
            days={days}
            onPointClick={onPoint}
          />
          <PeriodRecoverySection id="wk-recovery" hint="本周逐日静息心率、HRV 与睡眠时长联动" rec={rec} footerText="本周均值见顶部总结卡片；系统无深浅睡分期数据。" />

          {lifestyle && (
            <Section id="wk-lifestyle" title="生活日志与夜间低氧风险" hint="统计本周饮酒（Day+1 观察）、周均体重波动、夜班与夜间最低血氧">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Metric label="饮酒天数" value={alcDays} unit="晚" tone={alcDays > 0 ? 'warn' : 'default'} hint={numOrNull(lifestyle['alcohol_day_plus_1_avg_sleep_score']) != null ? `Day+1 均睡分 ${numOrNull(lifestyle['alcohol_day_plus_1_avg_sleep_score'])}` : '无饮酒记录'} size="sm" />
                <Metric label="周体重波动" value={numOrNull(weightWeekly?.['delta_kg']) ?? '—'} unit="kg" tone={String(weightWeekly?.['tier'] ?? 'none').includes('warn') ? 'warn' : 'default'} hint={numOrNull(weightWeekly?.['cur_mean_kg']) != null ? `本周均重 ${numOrNull(weightWeekly?.['cur_mean_kg'])} kg` : '本周体重样本不足 3 天'} size="sm" />
                <Metric label="夜班天数" value={numOrNull(lifestyle['night_shift_days_count']) ?? 0} unit="天" size="sm" />
                <Metric label="最低血氧 <80%" value={spo2Days} unit="晚" tone={spo2Days > 0 ? 'warn' : 'default'} hint={numOrNull(lifestyle['min_spo2']) != null ? `本周最低 ${numOrNull(lifestyle['min_spo2'])}%` : '无血氧数据'} size="sm" />
              </div>
              {Array.isArray(lifestyle['gentle_alerts']) && <GentleAlertList alerts={lifestyle['gentle_alerts'] as Array<Record<string, string>>} forceWarn fallbackTitle="温和警示" />}
              {Array.isArray(lifestyle['days']) && (
                <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-7">
                  {(lifestyle['days'] as Array<Record<string, unknown>>).map((d) => {
                    const dateStr = String(d['date'] ?? '')
                    const [alc, nPrev, nToday, sp, spLow] = [Boolean(d['alcohol_prev']), Boolean(d['night_shift_prev']), Boolean(d['night_shift_today']), numOrNull(d['spo2_lowest']), Boolean(d['spo2_below_80'])]
                    return (
                      <div key={dateStr} className="rounded-[var(--hs-r-sm)] border p-2 text-[var(--hs-fs-micro)]" style={{ borderColor: spLow || alc ? '#e2a93b' : 'var(--hs-border)', background: spLow || alc ? 'rgba(245, 180, 65, 0.10)' : 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}>
                        <div className="font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>{dateStr.slice(5)}</div>
                        <div className="mt-1 space-y-0.5">
                          {alc && <div style={{ color: 'var(--hs-p2)' }}>酒(D+1)</div>}
                          {(nPrev || nToday) && <div>{nToday ? '夜班' : '下夜班'}</div>}
                          {sp != null && <div style={{ color: spLow ? 'var(--hs-p2)' : 'var(--hs-ink-3)' }}>SpO2 {sp}%</div>}
                          {!alc && !nPrev && !nToday && sp == null && <div style={{ color: 'var(--hs-ink-4)' }}>—</div>}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </Section>
          )}

          <Section id="wk-goals" title="五项长期目标进展" hint="基线取上一周 · 含四季动态权重">
            {goals ? <GoalProgressGrid goals={goals} compact /> : <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本期未包含目标进展数据。</p>}
          </Section>

          <Section id="wk-exec" title="计划执行">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
              <Metric label="实际运动天数" value={days.filter((d) => (d.total ?? 0) > 0).length} unit="天" size="sm" />
              <Metric label="计划训练" value={numOrNull(planVs['planned_sessions']) ?? 0} unit="节" size="sm" />
              <Metric label="已建计划" value={numOrNull(planVs['created_sessions']) ?? 0} unit="节" size="sm" />
              <Metric label="已上传" value={numOrNull(planVs['uploaded_sessions']) ?? 0} unit="节" size="sm" />
              <Metric
                label="执行判定"
                value={numOrNull(execution['judged_days']) ?? '—'}
                unit="天"
                hint={(numOrNull(planVs['planned_sessions']) ?? 0) === 0 ? '本周未绑定计划故不作对照判定' : missingDays.length ? `${missingDays.length} 天未判定` : undefined}
                size="sm"
              />
            </div>
          </Section>

          <TierLabel>底部 · 追溯</TierLabel>
          <div className="space-y-[var(--hs-gap-sm)]">
            <Appendix title="详细分析与建议">
              <p>本周负荷 {numOrNull(load['total_combined']) ?? 0} 分，静息心率 {numText(recovery['resting_heart_rate_avg'])} bpm（<Delta value={numOrNull(deltaPrev['resting_heart_rate_avg'])} unit=" bpm" goodDirection="down" />），HRV {numText(recovery['hrv_avg'])} ms。</p>
              <p>建议基于以上三项与 ACWR 状态调整下周强度；本系统不提供医学诊断，结论仅用于训练管理。</p>
            </Appendix>
            <Appendix title="数据来源">
              <p>Garmin 原始快照 → 标准层 → 周报聚合；规则版本见日报。</p>
              <p style={{ color: 'var(--hs-ink-4)' }}>生成时间 {r.week_start} 当周 · 覆盖 {numOrNull(review['days_with_data']) ?? 0}/7 天</p>
            </Appendix>
            <Appendix title="本周策略版本变化">
              {changes.length ? (
                <ul className="space-y-1">
                  {changes.map((c) => (
                    <li key={c.event_id}>
                      · {c.changed_at?.slice(0, 16).replace('T', ' ') ?? '—'} · {CHANGE_TYPE_LABEL[c.change_type ?? ''] ?? c.change_type ?? '变更'}
                      {c.version_number ? ` ${c.version_number}` : ''} —— {c.reason || '未记录变更原因'}
                      {c.effective_at ? `（生效 ${c.effective_at.slice(0, 16).replace('T', ' ')}）` : ''}
                    </li>
                  ))}
                </ul>
              ) : (
                <p>本周无策略版本变化。</p>
              )}
              <p style={{ color: 'var(--hs-ink-4)' }}>策略版本变化不会自动重算历史报告；对本周训练无可确认实质影响时，不编造影响结论。</p>
            </Appendix>
            <Appendix title="计划偏差与调整原因"><p>{r.deviation_reason || '本期未记录计划偏差原因。'}</p></Appendix>
            <Appendix title="数据限制">
              <p>· 睡眠仅有总时长与起止时间，无深浅睡分期。</p>
              <p>· ACWR 需要足够历史负荷，早期周期可能标记为「不可计算」。</p>
              <p>· 跨运动类型可比性未验证的类型会单独标注，不参与综合负荷结论。</p>
            </Appendix>
          </div>
        </>
      )}
    </PeriodReportShell>
  )
}
