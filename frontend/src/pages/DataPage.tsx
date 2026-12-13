import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { api, ApiError } from '../api/client'
import type { Baseline, SeriesResponse } from '../api/types'
import { baseChartOption, categoryXAxis, Chart, valueYAxis } from '../components/ui/Chart'
import { DateRangeBar, Metric, Page, Section } from '../components/ui/layout'
import { addDays, todayISO } from '../lib/date'

interface MetricDef {
  series: string; baseline?: string; group: 'recovery' | 'sleep' | 'body'
  label: string; unit: string; scale?: number; digits?: number; garminHrvBand?: boolean
}

const METRIC_GROUPS: ReadonlyArray<[MetricDef['group'], string]> = [['recovery', '恢复体征'], ['sleep', '睡眠'], ['body', '身体与活动']]
const GROUP_COLORS: Record<MetricDef['group'], { line: string; area: string }> = {
  recovery: { line: '#FF5A1F', area: 'rgba(255, 90, 31, 0.12)' },
  sleep: { line: '#7C3AED', area: 'rgba(124, 58, 237, 0.12)' },
  body: { line: '#10B981', area: 'rgba(16, 185, 129, 0.12)' },
}
const DATA_PRESETS = [{ label: '近 7 天', days: 6 }, { label: '近 30 天', days: 29 }, { label: '近 90 天', days: 89 }] as const
const METRICS: MetricDef[] = [
  { series: 'restingHeartRate', baseline: 'resting_heart_rate', group: 'recovery', label: '静息心率', unit: 'bpm' },
  { series: 'hrvLastNightAvg', baseline: 'hrv_last_night_avg', group: 'recovery', label: 'HRV（夜均）', unit: 'ms', garminHrvBand: true },
  { series: 'bodyBatteryMorning', group: 'recovery', label: '身体电量（晨起）', unit: '' },
  { series: 'bodyBatteryWake', group: 'recovery', label: '身体电量（同步时刻）', unit: '' },
  { series: 'sleepDurationSec', baseline: 'sleep_duration_sec', group: 'sleep', label: '睡眠时长', unit: 'h', scale: 1 / 3600, digits: 1 },
  { series: 'sleepScore', group: 'sleep', label: '睡眠得分', unit: '分' },
  { series: 'weightKg', group: 'body', label: '体重', unit: 'kg', digits: 1 },
  { series: 'steps', group: 'body', label: '步数', unit: '步' },
  { series: 'activeCalories', group: 'body', label: '活动消耗', unit: 'kcal' },
  { series: 'spo2Avg', group: 'body', label: '血氧饱和度', unit: '%' },
  { series: 'respirationAvg', group: 'body', label: '呼吸率', unit: '次/分' },
]

const baselineCaption = (b: Baseline) =>
  `${b.window_days === 0 ? '全历史' : `${b.window_days} 天`} · ${
    b.threshold_high !== null && b.threshold_low !== null ? '区间' : b.threshold_high !== null ? '均值 + 1σ' : b.threshold_low !== null ? '均值 − 1σ' : '—'
  }`

const mkMarkLine = (yAxis: number, name: string, color: string, isMean = false) => ({
  yAxis, name,
  lineStyle: { type: 'dashed' as const, color, width: isMean ? 1.8 : 1.4 },
  label: {
    show: true, formatter: '{b}', fontSize: isMean ? 11 : 10, fontWeight: isMean ? 700 : 600, color,
    position: (isMean ? 'insideEndTop' : 'insideStartTop') as 'insideEndTop' | 'insideStartTop',
    backgroundColor: isMean ? 'rgba(255,255,255,0.92)' : 'rgba(255,255,255,0.9)',
    padding: isMean ? [2, 6] : [2, 5], borderRadius: isMean ? 4 : 3,
  },
})

export default function DataPage() {
  const [metricKey, setMetricKey] = useState(METRICS[0].series)
  const [from, setFrom] = useState(() => addDays(todayISO(), -29))
  const [to, setTo] = useState(() => todayISO())

  const def = METRICS.find((m) => m.series === metricKey) ?? METRICS[0]
  const fetchSeries = (metric: string, enabled = true) =>
    useQuery<SeriesResponse, ApiError>({
      queryKey: ['series', metric, from, to],
      queryFn: () => api.get(`/api/data/series?metric=${metric}&from=${from}&to=${to}`),
      enabled, retry: false,
    })

  const series = fetchSeries(metricKey)
  const bandLow = fetchSeries('hrvLowUpper', Boolean(def.garminHrvBand))
  const bandHigh = fetchSeries('hrvBalancedHigh', Boolean(def.garminHrvBand))
  const baseline = useQuery<Baseline, ApiError>({
    queryKey: ['baseline', def.baseline],
    queryFn: () => api.get(`/api/data/baseline?metric=${def.baseline}`),
    enabled: Boolean(def.baseline), retry: false,
  })

  const points = series.data?.points ?? []
  const scaled = useMemo(() => points.map((p) => (def.scale ? p.value * def.scale : p.value)), [points, def.scale])
  const stats = useMemo(() => {
    if (scaled.length === 0) return null
    const sorted = [...scaled].sort((a, b) => a - b)
    const mid = Math.floor(sorted.length / 2)
    return {
      n: scaled.length, latest: scaled[scaled.length - 1],
      avg: scaled.reduce((a, b) => a + b, 0) / scaled.length,
      min: sorted[0], max: sorted[sorted.length - 1],
      median: sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid],
    }
  }, [scaled])

  const digits = def.digits ?? 0
  const groupTheme = GROUP_COLORS[def.group]
  const unitSuffix = def.unit ? ` ${def.unit}` : ''
  const b = baseline.data
  const scaleVal = (v: number) => (def.scale ? v * def.scale : v)

  const markLines = [
    ...(stats ? [mkMarkLine(Number(stats.avg.toFixed(digits)), `均值 ${stats.avg.toFixed(digits)}${unitSuffix}`, groupTheme.line, true)] : []),
    ...(b && !def.garminHrvBand
      ? ([['阈值下', b.threshold_low], ['阈值上', b.threshold_high]] as const).flatMap(([tag, raw]) =>
          raw != null ? [mkMarkLine(scaleVal(raw), `${tag} ${scaleVal(raw).toFixed(digits)}${unitSuffix}`, '#EA580C')] : [],
        )
      : []),
  ]

  const dates = points.map((p) => p.date)
  const align = (resp?: SeriesResponse) => {
    const m = new Map((resp?.points ?? []).map((p) => [p.date, p.value]))
    return dates.map((d) => m.get(d) ?? null)
  }

  const bandSeries: EChartsOption['series'] = def.garminHrvBand
    ? ([['低区上沿（R-001 判定线）', bandLow.data, '#EA580C'], ['平衡区上沿（加量参考）', bandHigh.data, '#0284C7']] as const).map(
        ([name, resp, color]) => ({
          name, type: 'line' as const, smooth: false, symbol: 'none', connectNulls: false,
          data: align(resp), lineStyle: { width: 1.2, type: 'dashed' as const, color }, itemStyle: { color },
        }),
      )
    : []

  const option: EChartsOption = baseChartOption({
    grid: { left: 52, right: 24, top: 32, bottom: 40, containLabel: false },
    xAxis: categoryXAxis(dates, { axisLabel: { fontSize: 10, rotate: 30, color: '#6b7280' } }),
    yAxis: valueYAxis(undefined, { scale: true, splitLine: undefined }),
    series: [
      {
        name: def.label, type: 'line', smooth: true, showSymbol: points.length <= 40, symbolSize: 5, data: scaled,
        lineStyle: { width: 2.2, color: groupTheme.line }, itemStyle: { color: groupTheme.line }, areaStyle: { color: groupTheme.area },
        markLine: markLines.length ? { silent: true, symbol: 'none', data: markLines } : undefined,
      },
      ...bandSeries,
    ],
  })

  return (
    <Page className="space-y-[var(--hs-gap)] py-[var(--hs-gap)]">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>数据趋势</h1>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>单指标趋势 · 个人基线与判定阈值</p>
        </div>
        <DateRangeBar idPrefix="data" from={from} to={to} onChange={(f, t) => { setFrom(f); setTo(t) }} presets={DATA_PRESETS} />
      </header>

      <div className="hs-card space-y-2.5 !py-3.5" aria-label="指标分类选择">
        {METRIC_GROUPS.map(([gKey, gLabel]) => (
          <div key={gKey} className="flex flex-wrap items-center gap-1.5">
            <span className="w-20 shrink-0 text-[var(--hs-fs-micro)] font-semibold" style={{ color: 'var(--hs-ink-4)' }}>{gLabel}</span>
            {METRICS.filter((m) => m.group === gKey).map((m) => {
              const active = m.series === metricKey
              return (
                <button
                  key={m.series}
                  type="button"
                  onClick={() => setMetricKey(m.series)}
                  className={`rounded-[var(--hs-r-sm)] border px-2.5 py-1 text-[var(--hs-fs-small)] font-medium transition ${active ? 'hs-btn-active' : 'hover:bg-[var(--hs-surface-2)]'}`}
                  style={active ? undefined : { borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink-2)' }}
                >
                  {m.label}
                </button>
              )
            })}
          </div>
        ))}
      </div>

      {series.isLoading && <div className="hs-card hs-skeleton h-32" />}
      {series.error && (
        <div className="hs-card">
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>读取失败：[{series.error.code}] {series.error.message}</p>
          <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>可先缩小日期范围后重试；若仍失败，请在运维台检查数据同步状态。</p>
        </div>
      )}
      {series.data && points.length === 0 && (
        <div className="hs-card">
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-2)' }}>所选区间没有「{def.label}」数据。</p>
          <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>可调整时间范围，或先在运维台确认当天数据已同步。</p>
        </div>
      )}

      {stats && (
        <>
          <div className="grid grid-cols-2 gap-[var(--hs-gap-sm)] sm:grid-cols-5">
            {([['最新', stats.latest], ['均值', stats.avg], ['中位数', stats.median], ['最低', stats.min], ['最高', stats.max]] as const).map(([label, val]) => (
              <Metric key={label} label={label} value={val.toFixed(digits)} unit={def.unit} size="md" />
            ))}
          </div>
          <Section
            title={`${def.label}（${from} ~ ${to}）`}
            hint={def.garminHrvBand ? 'Garmin 自带 HRV 基线带（低区上沿 / 平衡区上沿）' : b ? `个人基线 v${b.version} · ${baselineCaption(b)}${b.mature ? '' : ' · 未成熟'}` : '无个人基线'}
          >
            <Chart option={option} height={360} />
            <p className="mt-2 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
              共 {stats.n} 个数据点
              {def.garminHrvBand ? '（橙虚线 = Garmin 低区上沿，低于即「恢复不足」；青虚线 = 平衡区上沿，高于即有加量余力）' : markLines.length ? '（虚线为实际判定阈值：低于/高于即触发对应规则）' : ''}
            </p>
          </Section>
        </>
      )}
    </Page>
  )
}
