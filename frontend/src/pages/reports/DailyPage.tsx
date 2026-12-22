/** 日报页（三层展开：当日结论 / 前一日训练回顾与睡眠恢复 / 详细追溯）。 */
import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { WeeklyPlan } from '../../api/types'
import { addDays, mondayOf, todayISO } from '../../lib/date'
import { findLoadDay, toLoadDays } from '../../lib/loadSeries'
import { buildHeadline } from '../../lib/headline'
import { markedSet, numOrNull } from '../../lib/reports'
import { invalidateReport, useDaily, useLoadSeries, usePushEnabled, useRecoverySeries, useReportIndex } from '../../hooks/reportQueries'
import { useActionMutation } from '../../hooks/useActionMutation'
import { Metric, Page, Section, TierLabel } from '../../components/ui/layout'
import { DateNav } from '../../components/ui/DateNav'
import { TierNav } from '../../components/ui/TierNav'
import { PointPopover, type PointDetail } from '../../components/ui/PointPopover'
import { ACWR_STATE_LABEL, buildLoadPointDetail, LoadAcwrChart, MultiRecoveryChart, TrendLine } from '../../components/reports/shared'
import { DailyHeadlineSection } from '../../components/reports/daily/DailyHeadlineSection'
import { DailyCoachCard } from '../../components/reports/daily/DailyCoachCard'
import { DailyLifestyleCard } from '../../components/reports/daily/DailyLifestyleCard'
import { DailyAppendixSection } from '../../components/reports/daily/DailyAppendixSection'
import { DailyTrainingTable } from '../../components/reports/daily/DailyTrainingTable'
import { DailySkeletonBlock } from '../../components/reports/daily/DailySkeleton'
import { hhmm } from '../../components/reports/daily/format'
import { StandardSourceModal } from '../../components/StandardSourceModal'
import type { ChartPoint } from '../../components/ui/Chart'

const LOAD_WINDOW_DAYS = 56
const TIERS = [
  { id: 'tier-top', label: '结论' }, { id: 'sec-training', label: '训练' },
  { id: 'sec-sleep', label: '睡眠' }, { id: 'sec-recovery', label: '恢复' }, { id: 'tier-bottom', label: '详情' },
]

export default function DailyPage() {
  const qc = useQueryClient()
  const [day, setDay] = useState(() => todayISO())
  const [showSource, setShowSource] = useState(false)
  const [detail, setDetail] = useState<PointDetail | null>(null)
  const [pushMsg, setPushMsg] = useState<string | null>(null)

  const index = useReportIndex('daily')
  const pushEnabled = usePushEnabled()
  const { data, isLoading, error } = useDaily(day)
  const err = error as ApiError | null
  const notFound = err instanceof ApiError && err.status === 404

  const from = addDays(day, -LOAD_WINDOW_DAYS)
  const loadSeries = useLoadSeries(from, day)
  const rec = useRecoverySeries(from, day, { includeBodyBattery: true, sliceLast: 21 })

  const weekStart = mondayOf(day)
  const weeklyPlan = useQuery<WeeklyPlan, ApiError>({
    queryKey: ['weeklyPlan', weekStart, 'confirmedOnly'],
    queryFn: () => api.get(`/api/plan/weekly/${weekStart}?confirmed_only=true`),
    retry: false,
  })
  const todayPlanDay = useMemo(() => (weeklyPlan.data?.days ?? []).find((d) => d.date === day) ?? null, [weeklyPlan.data, day])

  const [actionErr, setActionErr] = useState<string | null>(null)
  const invalidate = (targetDay: string = day) => {
    setActionErr(null)
    invalidateReport(qc, 'daily', targetDay)
    qc.invalidateQueries({ queryKey: ['dailyProposal', targetDay] })
    qc.invalidateQueries({ queryKey: ['environment', 'today'] })
    qc.invalidateQueries({ queryKey: ['load-series'] })
    qc.invalidateQueries({ queryKey: ['series'] })
  }
  const runSync = useActionMutation<unknown, string>({
    mutationFn: (targetDay) => api.post('/api/ops/sync', { mode: 'incremental', date: targetDay, refresh: true }),
    onSuccess: (_res, targetDay) => invalidate(targetDay),
    onError: (e) => setActionErr(`同步失败：[${e.code}] ${e.message}`),
  })
  const runAnalyze = useActionMutation<unknown, string>({
    mutationFn: (targetDay) => api.post(`/api/reports/daily/analyze?date=${targetDay}`, {}),
    onSuccess: (_res, targetDay) => invalidate(targetDay),
    onError: (e) => setActionErr(`分析失败：[${e.code}] ${e.message}`),
  })
  const runGenerate = useActionMutation<unknown, string>({
    mutationFn: (targetDay) => api.post(`/api/reports/daily/generate?date=${targetDay}`, {}),
    onSuccess: (_res, targetDay) => invalidate(targetDay),
    onError: (e) => setActionErr(`生成失败：[${e.code}] ${e.message}`),
  })
  const pushDing = useActionMutation<{ ok: boolean; error?: string | null }, string>({
    mutationFn: (targetDay) => api.post(`/api/reports/daily/push?date=${targetDay}`, {}),
    onSuccess: (res) => setPushMsg(res.ok ? '已推送至钉钉群' : `推送失败：${res.error ?? '未知错误'}`),
    onError: (e) => setPushMsg(`推送失败：${e.message}`),
  })

  const headline = useMemo(() => (data ? buildHeadline(data) : null), [data])
  const loadDays = useMemo(() => toLoadDays(loadSeries.data), [loadSeries.data])
  const reportDay = useMemo(() => (data ? findLoadDay(loadSeries.data?.days, data.date.slice(5)) : undefined), [loadSeries.data, data])
  const prevDay = useMemo(() => (data ? findLoadDay(loadSeries.data?.days, addDays(data.date, -1).slice(5)) : undefined), [loadSeries.data, data])
  const acwrValue = reportDay?.acwr != null ? Number(reportDay.acwr) : (data?.acwr?.acwr_42d ?? null)
  const acwrState = reportDay?.acwr_state ?? null
  const prevLoad = useMemo(() => {
    if (prevDay?.total != null) return Number(prevDay.total)
    const yt = (data?.yesterday_training ?? {}) as Record<string, unknown>
    const vals = ((yt['activities'] ?? yt['items'] ?? []) as Record<string, unknown>[]).map((a) => Number(a['load'])).filter(Number.isFinite)
    return vals.length ? vals.reduce((s, v) => s + v, 0) : null
  }, [prevDay, data])

  const onLoadPoint = (p: ChartPoint) => { const hit = findLoadDay(loadSeries.data?.days, p.date); if (hit) setDetail(buildLoadPointDetail(hit, 'daily')) }
  const onSleepPoint = (p: ChartPoint) =>
    setDetail({ title: `${p.date} 睡眠`, subtitle: p.series, rows: [{ label: '睡眠时长', value: `${p.value} 小时` }], note: '本系统仅接入睡眠时长与起止时间，无深浅睡分期，因此不做分期质量判断。' })

  const recovery = (data?.recovery ?? {}) as Record<string, unknown>
  const sleep = (data?.sleep ?? {}) as Record<string, unknown>
  const spo2Low = numOrNull(sleep['lowest_spo2'])
  const lnRmssd = numOrNull(recovery['ln_rmssd'])
  const lnRmssdRr = numOrNull(recovery['ln_rmssd_rr_ratio'])
  const paraSat = Boolean(recovery['parasympathetic_saturation'])
  const aerAcwr28 = numOrNull(recovery['aerobic_acwr_28d']) ?? numOrNull(reportDay?.aerobic_acwr_28d)
  const strAcwr28 = numOrNull(recovery['strength_acwr_28d']) ?? numOrNull(reportDay?.strength_acwr_28d)
  const inActEnv = (recovery['in_activity_env'] ?? null) as Record<string, unknown> | null
  const isBusy = runSync.isPending || runAnalyze.isPending || runGenerate.isPending || pushDing.isPending

  return (
    <Page>
      <div className="grid grid-cols-1 gap-[var(--hs-gap)] lg:grid-cols-[1fr_120px]">
        <div className="min-w-0 space-y-[var(--hs-gap)]">
          <header className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-baseline gap-2">
              <h1 className="text-[var(--hs-fs-h1)] font-bold tracking-tight" style={{ color: 'var(--hs-ink)' }}>日报</h1>
              <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>分层阅读 · 快速决策 → 深入追溯</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <DateNav mode="daily" value={day} onChange={setDay} marked={markedSet(index.data?.items)} />
              <button className="hs-btn" onClick={() => runSync.mutate(day)} disabled={isBusy}>{runSync.isPending ? '同步中…' : '同步数据'}</button>
              <button
                className="hs-btn"
                onClick={() => { setPushMsg(null); pushDing.mutate(day) }}
                disabled={isBusy || !pushEnabled.data?.enabled}
                title={pushEnabled.data?.enabled ? '把当前日报推送到钉钉群' : '未配置 DINGTALK_WEBHOOK'}
              >
                {pushDing.isPending ? '推送中…' : '推送至钉钉'}
              </button>
            </div>
          </header>

          {pushMsg && <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>{pushMsg}</p>}
          {actionErr && <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p1)' }}>{actionErr}</p>}
          {isLoading && <DailySkeletonBlock />}

          {notFound && (
            <Section title="这一天还没有日报">
              <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>{day} 的报告尚未生成。可先「同步数据」从 Garmin 拉取，或直接生成。</p>
              <div className="flex gap-2">
                <button className="hs-btn hs-btn-primary" onClick={() => runGenerate.mutate(day)} disabled={isBusy}>{runGenerate.isPending ? '生成中…' : '生成该日报告'}</button>
              </div>
            </Section>
          )}

          {error && !notFound && <Section title="读取失败"><p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>[{err?.code}] {err?.message}</p></Section>}

          {data && headline && (
            <>
              <TierLabel id="tier-top">顶部 · 当日结论</TierLabel>
              <DailyHeadlineSection report={data} headline={headline} weekPlanDay={todayPlanDay} weekPlanStatus={weeklyPlan.data?.status ?? null} busy={isBusy} onReanalyze={() => runAnalyze.mutate(day)} />
              <DailyLifestyleCard report={data} />
              <DailyCoachCard day={day} onConfirmed={() => invalidate(day)} />

              <TierLabel>中部 · 训练与恢复回顾</TierLabel>
              <Section id="sec-training" title="前一日运动训练回顾" hint="训练内容、分类型负荷与 ACWR（点击图上任意点看当日明细）">
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Metric
                    label="有氧 / 力量 ACWR (7:28)"
                    value={acwrValue != null ? acwrValue.toFixed(2) : '—'}
                    hint={[
                      aerAcwr28 != null ? `有氧 ${aerAcwr28.toFixed(2)}` : null,
                      strAcwr28 != null ? `力量 ${strAcwr28.toFixed(2)}` : null,
                      acwrValue != null && !aerAcwr28 ? (acwrState ? (ACWR_STATE_LABEL[acwrState] ?? acwrState) : '实时值') : null,
                    ].filter(Boolean).join(' · ') || (data.acwr?.note ?? '不可计算')}
                    tone={acwrValue != null && acwrValue >= 1.5 ? 'risk' : acwrValue != null && acwrValue >= 1.3 ? 'warn' : 'default'}
                    size="sm"
                  />
                  <Metric label="综合负荷" value={prevLoad != null ? prevLoad.toFixed(2) : '—'} unit="分" hint="前一日各运动类型累计之和" size="sm" />
                  <Metric label="可计算活动" value={prevDay ? Object.keys(prevDay.by_sport ?? {}).length : '—'} unit="类" hint={prevDay?.not_computable?.length ? `${prevDay.not_computable.length} 项不可计算` : '无缺失'} size="sm" />
                  <Metric label="睡眠时长" value={hhmm(sleep['duration_sec'])} hint="前一夜" size="sm" />
                </div>
                {inActEnv && (
                  <div className="flex flex-wrap items-center gap-2 rounded-[var(--hs-r-sm)] border px-3 py-1.5 text-[var(--hs-fs-micro)]" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}>
                    <span className="font-semibold">训练中实测环境（FIT/Garmin）：</span>
                    {numOrNull(inActEnv['altitude_m']) != null && <span>海拔 {Math.round(Number(inActEnv['altitude_m']))} m</span>}
                    {numOrNull(inActEnv['temp_c']) != null && <span>气温 {Number(inActEnv['temp_c']).toFixed(1)} °C</span>}
                    {numOrNull(inActEnv['humidity_pct']) != null && <span>湿度 {Math.round(Number(inActEnv['humidity_pct']))}%</span>}
                    {numOrNull(inActEnv['wbgt_c']) != null && <span>估算 WBGT {Number(inActEnv['wbgt_c']).toFixed(1)} °C</span>}
                  </div>
                )}
                <LoadAcwrChart days={loadDays} onPointClick={onLoadPoint} />
                <DailyTrainingTable report={data} />
                {data.acwr?.note && <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>{data.acwr.note}</p>}
              </Section>

              <Section id="sec-sleep" title="睡眠报告" hint="时长、最低血氧与规律性；系统无睡眠分期数据">
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                  <Metric label="睡眠时长" value={hhmm(sleep['duration_sec'])} size="sm" />
                  <Metric label="入睡" value={sleep['start_ts'] ? String(sleep['start_ts']).slice(11, 16) : '—'} size="sm" />
                  <Metric label="起床" value={sleep['end_ts'] ? String(sleep['end_ts']).slice(11, 16) : '—'} size="sm" />
                  <Metric label="睡眠评分" value={numOrNull(recovery['sleep_score']) ?? '—'} hint="来自设备；与分期无关" size="sm" />
                  <Metric label="最低血氧" value={spo2Low != null ? `${spo2Low}%` : '—'} tone={spo2Low != null && spo2Low < 80 ? 'warn' : 'default'} hint="夜间 SpO2 最低值" size="sm" />
                </div>
                <TrendLine points={rec.sleep} unit="h" label="睡眠时长" onPointClick={onSleepPoint} />
              </Section>

              <Section id="sec-recovery" title="恢复指标（近 21 天）" hint="静息心率（bpm）/ HRV 夜均（ms）/ 晨起身体电量（%）联动对照">
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
                  <Metric label="静息心率" value={numOrNull(recovery['resting_heart_rate']) ?? '—'} unit="bpm" size="sm" />
                  <Metric label="HRV 夜均" value={numOrNull(recovery['hrv_last_night_avg']) ?? '—'} unit="ms" size="sm" />
                  <Metric label="ln rMSSD" value={lnRmssd != null ? lnRmssd.toFixed(2) : '—'} hint={paraSat ? '识别副交感饱和（非假红旗）' : '自然对数基线'} tone={paraSat ? 'good' : 'default'} size="sm" />
                  <Metric label="ln rMSSD/R-R" value={lnRmssdRr != null ? lnRmssdRr.toFixed(2) : '—'} hint="HRV-心率比值双轨" size="sm" />
                  <Metric label="晨起电量" value={numOrNull(recovery['body_battery_morning']) ?? '—'} size="sm" />
                  <Metric label="睡眠评分" value={numOrNull(recovery['sleep_score']) ?? '—'} size="sm" />
                </div>
                <MultiRecoveryChart rhr={rec.rhr} hrv={rec.hrv} secondary={{ label: '晨起电量', unit: '%', color: '#10b981', points: rec.bodyBattery, min: 0, max: 100 }} />
              </Section>

              <TierLabel id="tier-bottom">底部 · 详细追溯</TierLabel>
              <DailyAppendixSection key={data.date} report={data} busy={isBusy} onGenerateAnalysis={() => runAnalyze.mutate(day)} onShowSource={() => setShowSource(true)} />
            </>
          )}
        </div>
        {data && <TierNav items={TIERS} />}
      </div>
      {showSource && <StandardSourceModal day={day} onClose={() => setShowSource(false)} />}
      <PointPopover detail={detail} onClose={() => setDetail(null)} />
    </Page>
  )
}
