/** 月报页（三层展开：月度总结 / 五项长期目标进展与长期趋势 / 阶段评估）。 */
import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { MonthlyReport } from '../../api/types'
import { findLoadDay, toLoadDays } from '../../lib/loadSeries'
import { goalsOf, markedSet, monthlyGenState, num as numText, numOrNull } from '../../lib/reports'
import { invalidateReport, useLoadSeries, useMonthly, useRecoverySeries, useReportIndex } from '../../hooks/reportQueries'
import { useActionMutation } from '../../hooks/useActionMutation'
import { sportLabel } from '../../lib/sports'
import { Appendix, Delta, Metric, Section, TierLabel } from '../../components/ui/layout'
import { Chip } from '../../components/ui/badges'
import type { PointDetail } from '../../components/ui/PointPopover'
import type { ChartPoint } from '../../components/ui/Chart'
import { PeriodLoadSection, PeriodRecoverySection, PeriodReportShell } from '../../components/reports/PeriodReportShell'
import { buildLoadPointDetail, GoalProgressGrid } from '../../components/reports/shared'

const MONTHLY_TIERS = [
  { id: 'mo-training', label: '训练' },
  { id: 'mo-recovery', label: '恢复' },
  { id: 'mo-perf', label: '表现' },
  { id: 'mo-exec', label: '执行' },
]

function monthBounds(month: string) {
  const [y, m] = month.split('-').map(Number)
  return { start: `${month}-01`, end: `${month}-${String(new Date(y, m, 0).getDate()).padStart(2, '0')}` }
}

export default function MonthlyPage() {
  const qc = useQueryClient()
  const [month, setMonth] = useState(() => {
    const d = new Date()
    d.setDate(1)
    d.setMonth(d.getMonth() - 1)
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
  })
  const [detail, setDetail] = useState<PointDetail | null>(null)

  const report = useMonthly(month)
  const index = useReportIndex('monthly')
  const gen = monthlyGenState(month)
  const { start, end } = monthBounds(month)
  const series = useLoadSeries(start, end)
  const rec = useRecoverySeries(start, end)

  const [actionErr, setActionErr] = useState<string | null>(null)
  const generate = useActionMutation<MonthlyReport, string>({
    mutationFn: (targetMonth) => api.post(`/api/reports/monthly/generate?month=${targetMonth}`, {}),
    onSuccess: (res, targetMonth) => { setActionErr(null); invalidateReport(qc, 'monthly', res.month || targetMonth) },
    onError: (e) => setActionErr(`生成月报失败：[${e.code}] ${e.message}`),
  })
  const analyze = useActionMutation<MonthlyReport, string>({
    mutationFn: (targetMonth) => api.post(`/api/reports/monthly/analyze?month=${targetMonth}`, {}),
    onSuccess: (res, targetMonth) => { setActionErr(null); qc.invalidateQueries({ queryKey: ['monthly', res.month || targetMonth] }) },
    onError: (e) => setActionErr(`阶段评估分析失败：[${e.code}] ${e.message}`),
  })

  const r = report.data
  const err = report.error as ApiError | null
  const notFound = err instanceof ApiError && err.status === 404
  const errorText = actionErr || (err && !notFound ? `[${err.code}] ${err.message}` : null)
  const review = (r?.review ?? {}) as Record<string, unknown>
  const gp = (r?.goal_progress ?? {}) as Record<string, unknown>
  const deltaMonth = (gp['delta_vs_prev_month'] ?? {}) as Record<string, number | null>
  const goals = goalsOf(r)
  const days = useMemo(() => toLoadDays(series.data), [series.data])
  const bySport = (review['load_by_sport'] as Record<string, number>) ?? {}
  const avgRhr = numOrNull(rec.rhr.length ? rec.rhr.reduce((s, p) => s + p.value, 0) / rec.rhr.length : null)
  const adherenceText = r?.adherence != null ? `${Math.round(r.adherence * 100)}%` : '—'
  const onPoint = (p: ChartPoint) => { const hit = findLoadDay(series.data?.days, p.date); if (hit) setDetail(buildLoadPointDetail(hit, 'monthly')) }

  return (
    <PeriodReportShell
      title="月报"
      subtitle="每月 1 日 08:00 回顾上一月"
      mode="monthly"
      value={month}
      onChange={setMonth}
      marked={markedSet(index.data?.items)}
      notice={gen.due ? undefined : `将于 ${gen.text} 生成`}
      errorText={errorText}
      isLoading={report.isLoading}
      showEmpty={notFound}
      emptyTitle={`${month} 月报尚未生成`}
      emptyText={gen.due ? '已过生成时点，可立即生成。' : `将于 ${gen.text} 自动生成；现在也可手动生成。`}
      generating={generate.isPending || analyze.isPending}
      onGenerate={() => generate.mutate(month)}
      hasReport={Boolean(r)}
      tiers={MONTHLY_TIERS}
      detail={detail}
      onCloseDetail={() => setDetail(null)}
    >
      {r && (
        <>
          <TierLabel>顶部 · 月度总结</TierLabel>
          <Section>
            <p className="text-[var(--hs-fs-h3)] leading-relaxed" style={{ color: 'var(--hs-ink)' }}>
              {month} 月：综合负荷 {numOrNull(review['load_total']) ?? 0} 分，{numOrNull(review['days_with_data']) ?? 0} 天有数据，计划依从率 {adherenceText}
              {deltaMonth['adherence'] != null ? (
                <>（较上月 <Delta value={Math.round(deltaMonth['adherence'] * 100)} unit="pp" goodDirection="up" />）</>
              ) : (
                '（无上月对比基线）'
              )}
              。
            </p>
            <div className="hs-divider" />
            <div className="hs-label mb-1">五项长期目标进展</div>
            {goals ? <GoalProgressGrid goals={goals} compact /> : <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本期未包含目标进展数据。</p>}
            <div className="hs-divider" />
            <div className="flex flex-wrap items-center gap-2">
              <span className="hs-label">关键结论</span>
              <Chip tone="p4">有数据 {numOrNull(review['days_with_data']) ?? 0} 天</Chip>
              {numOrNull(review['rest_days']) ? <Chip tone="p1">休息 {numText(review['rest_days'], 0)} 天</Chip> : null}
              {numOrNull(review['reduce_days']) ? <Chip tone="p2">降级 {numText(review['reduce_days'], 0)} 天</Chip> : null}
              {avgRhr != null && (
                <Chip tone="p3">
                  静息心率均值 {avgRhr.toFixed(0)} bpm
                  <Delta value={numOrNull(deltaMonth['resting_heart_rate_avg'])} unit=" bpm" goodDirection="down" />
                </Chip>
              )}
            </div>
          </Section>

          <TierLabel>中部 · 长期趋势</TierLabel>
          <PeriodLoadSection
            id="mo-training"
            title="训练与专项负荷（月度趋势）"
            hint="点击数据点看当日明细"
            bySport={bySport}
            extraMetric={<Metric label="月度总负荷" value={numOrNull(review['load_total']) ?? 0} unit="分" size="sm" />}
            days={days}
            onPointClick={onPoint}
          />
          <PeriodRecoverySection
            id="mo-recovery"
            rec={rec}
            topSlot={
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Metric label="平均体重" value={numText(gp['weight_avg_kg'])} unit="kg" delta={numOrNull(deltaMonth['weight_avg_kg'])} goodDirection="down" size="sm" />
                <Metric label="步数合计" value={numText(gp['steps_total'], 0)} size="sm" />
                <Metric label="活动热量" value={numText(gp['active_calories_total'], 0)} unit="kcal" size="sm" />
                <Metric label="依从率" value={adherenceText} size="sm" />
              </div>
            }
          />

          <Section id="mo-perf" title="运动表现与数据可比性">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {Object.entries(bySport).map(([k, v]) => (
                <Metric key={`p-${k}`} label={`${sportLabel(k) ?? k} 专项负荷`} value={v} unit="分" size="sm" />
              ))}
            </div>
            <p className="text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-4)' }}>
              运动表现仅在同一运动类型内部比较；跨类型综合负荷需该类型可比性验证通过，未验证的类型单独展示。
            </p>
          </Section>

          <Section id="mo-exec" title="计划执行">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Metric label="进阶日" value={numOrNull(review['progress_days']) ?? 0} unit="天" size="sm" />
              <Metric label="维持日" value={numOrNull(review['maintain_days']) ?? 0} unit="天" size="sm" />
              <Metric label="已评估" value={numOrNull(review['assessed_days']) ?? 0} unit="天" size="sm" />
              <Metric label="依从率" value={adherenceText} size="sm" />
            </div>
          </Section>

          <TierLabel>底部 · 阶段评估</TierLabel>
          <div className="space-y-[var(--hs-gap-sm)]">
            <Appendix title="阶段评估与下月建议">
              {r.long_term_adjustment ? (
                <p>{r.long_term_adjustment}</p>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <span>尚未生成长期目标偏离分析。</span>
                  <button className="hs-btn" onClick={() => analyze.mutate(month)} disabled={analyze.isPending || generate.isPending}>
                    {analyze.isPending ? '分析中…' : '生成阶段评估'}
                  </button>
                </div>
              )}
              <p style={{ color: 'var(--hs-ink-4)' }}>
                结论依据：五项长期目标较上月变化、ACWR 与恢复匹配度、计划依从率。阈值均为工程口径，非医学诊断。
              </p>
            </Appendix>
            <Appendix title="数据来源">
              <p>{month} 全月 Garmin 原始快照 → 标准层 → 月报聚合；覆盖 {numOrNull(review['days_with_data']) ?? 0} 天。</p>
            </Appendix>
            <Appendix title="计划执行偏差及原因">
              <p>
                {numOrNull(review['rest_days']) || numOrNull(review['reduce_days'])
                  ? `休息 ${numOrNull(review['rest_days']) ?? 0} 天、降级 ${numOrNull(review['reduce_days']) ?? 0} 天，属规则触发的主动调整。`
                  : '本月无规则触发的计划调整。'}
              </p>
            </Appendix>
            <Appendix title="数据限制">
              <p>· 睡眠无分期；月内缺数据的天不参与均值，也不按 0 填充。</p>
              <p>· 最大力量优先取复合动作修正 e1RM（r_eff ≤ 10），无满足条件组次时回退力量总吨位 Volume Load (kg)。</p>
              <p>· 体重与静息心率为实测，部分维度在无实测值时标注数据不足或以训练侧指标代理。</p>
            </Appendix>
          </div>
        </>
      )}
    </PeriodReportShell>
  )
}
