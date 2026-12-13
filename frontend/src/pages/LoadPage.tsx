/** 训练负荷与 ACWR：按运动类型或跨模态 HRSS / 力量 IWVL 堆叠柱 + 单轨 42d CTL / 7d ATL / TSB + ACWR。 */
import { useMemo, useState } from 'react'
import type { EChartsOption } from 'echarts'
import type { ApiError } from '../api/client'
import { baseChartOption, categoryXAxis, Chart, topLegend, valueYAxis } from '../components/ui/Chart'
import { DateRangeBar, Metric, Page, Section } from '../components/ui/layout'
import { useLoadSeries } from '../hooks/reportQueries'
import { addDays, todayISO } from '../lib/date'
import { sportColor, sportLabel, sportRank } from '../lib/sports'
import { ACWR_LINE_COLOR, ACWR_ZONES } from '../lib/acwr'

const VERIFY_LABELS: Record<string, string> = { insufficient: '可比性未验证（样本不足）', unregistered: '无专属公式，可比性待验证' }
const LOAD_PRESETS = [{ label: '近 7 天', days: 6 }, { label: '近 42 天', days: 41 }, { label: '近 90 天', days: 89 }] as const
const REFERENCE_IWVL_DIVISOR = 225.568

const stdIwvl = (raw?: number | null) => (raw == null || !Number.isFinite(raw) ? 0 : Math.round((raw / REFERENCE_IWVL_DIVISOR) * 10) / 10)
const stateLabel = (state: string) => ACWR_ZONES.find((z) => z.key === state)?.short ?? state

const mkBar = (name: string, color: string, data: number[]) => ({
  name, type: 'bar' as const, stack: 'load', barMaxWidth: 22,
  itemStyle: { color, borderColor: 'rgba(255,255,255,0.85)', borderWidth: 1 },
  emphasis: { focus: 'series' as const }, data,
})
const mkMetricLine = (name: string, color: string, data: number[], dashed = false) => ({
  name, type: 'line' as const, yAxisIndex: 0, smooth: true, symbol: 'none', data,
  lineStyle: { width: dashed ? 1.8 : 2, ...(dashed ? { type: 'dashed' as const } : {}), color }, itemStyle: { color },
})
const zoneLabel = (emphasize?: boolean) => ({
  show: true, position: 'insideRight' as const, offset: [-6, 0], borderRadius: 3,
  formatter: (p: { name?: string }) => p.name ?? '',
  ...(emphasize
    ? { fontSize: 10, fontWeight: 700, color: '#17794a', backgroundColor: 'rgba(255,255,255,0.88)', padding: [2, 5] }
    : { fontSize: 9, color: '#5b6673', backgroundColor: 'rgba(255,255,255,0.78)', padding: [2, 4] }),
})

export function TrainingLoadSection() {
  const [from, setFrom] = useState(() => addDays(todayISO(), -41))
  const [to, setTo] = useState(() => todayISO())
  const [barMode, setBarMode] = useState<'by_sport' | 'cross_modal'>('by_sport')

  const series = useLoadSeries(from, to)
  const seriesErr = series.error as ApiError | null
  const days = series.data?.days ?? []
  const sports = useMemo(
    () => [...new Set(days.flatMap((d) => Object.keys(d.by_sport ?? {})))].sort((a, b) => sportRank(a) - sportRank(b) || a.localeCompare(b)),
    [days],
  )

  const barSeries =
    barMode === 'cross_modal'
      ? [mkBar('有氧 HRSS', '#FF5A1F', days.map((d) => d.hrss_load ?? 0)), mkBar('力量 IWVL (标准分)', '#7C3AED', days.map((d) => stdIwvl(d.iwvl_load)))]
      : sports.map((sp) => mkBar(sportLabel(sp), sportColor(sp), days.map((d) => d.by_sport?.[sp] ?? 0)))

  const option: EChartsOption = baseChartOption({
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params: unknown) => {
        const list = (Array.isArray(params) ? params : [params]) as { axisValue?: string; seriesName?: string; value?: number | null; marker?: string }[]
        if (list.length === 0) return ''
        const date = list[0].axisValue ?? ''
        const day = days.find((d) => d.date === date)
        const lines = [`<b>${date}</b>`]
        for (const p of list) {
          if (p.seriesName === 'ACWR') {
            lines.push(p.value == null ? 'ACWR：不可计算' : `ACWR：${Number(p.value).toFixed(3)}（${stateLabel(day?.acwr_state ?? '')}）`)
          } else if (p.value) {
            lines.push(`${p.marker ?? ''}${p.seriesName}：${Number(p.value).toFixed(1)}`)
          }
        }
        if (day && day.total > 0) lines.push(`<b>合计：${day.total.toFixed(1)}</b>`)
        if (day && (day.hrss_load != null || day.iwvl_load != null)) {
          lines.push(`跨模态标准分：HRSS ${day.hrss_load != null ? day.hrss_load.toFixed(1) : '—'} · 力量 ${stdIwvl(day.iwvl_load).toFixed(1)}（原始 IWVL ${day.iwvl_load != null ? Math.round(day.iwvl_load) : '—'}）`)
        }
        if (day?.aerobic_efficiency != null) lines.push(`有氧效率 EF：${day.aerobic_efficiency.toFixed(3)}`)
        for (const nc of day?.not_computable ?? []) lines.push(`<span style="color:#b91c1c">不可计算：${sportLabel(nc.sport ?? '?')}${nc.reason ? `（${nc.reason}）` : ''}</span>`)
        for (const [sport, status] of Object.entries(day?.unverified_sports ?? {})) lines.push(`<span style="color:#92400e">${sportLabel(sport)}：${VERIFY_LABELS[status] ?? status}</span>`)
        if (day?.acwr_note) lines.push(`<span style="color:#92400e">${day.acwr_note}</span>`)
        return lines.join('<br/>')
      },
    },
    legend: topLegend({ textStyle: { fontSize: 11, color: '#6b7684' } }),
    grid: { left: 46, right: 58, top: 40, bottom: 44, containLabel: false },
    xAxis: categoryXAxis(days.map((d) => d.date), { axisLine: { lineStyle: { color: '#e3e7ec' } }, axisLabel: { fontSize: 10, rotate: 30, color: '#6b7684' } }),
    yAxis: [
      valueYAxis('负荷', { max: (v: { max: number }) => Math.max(10, Math.ceil(v.max * 1.15)), scale: true, splitLine: { lineStyle: { color: '#eef1f5' } } }),
      valueYAxis('ACWR', { min: 0, max: 2.2, splitLine: { show: false } }),
    ],
    series: [
      ...barSeries,
      mkMetricLine('CTL (42d)', '#2563EB', days.map((d) => d.ctl_42d ?? 0)),
      mkMetricLine('ATL (7d)', '#FF5A1F', days.map((d) => d.atl_7d ?? 0), true),
      mkMetricLine('TSB (42d)', '#10B981', days.map((d) => d.tsb_42d ?? 0)),
      {
        name: 'ACWR', type: 'line', yAxisIndex: 1, smooth: false, symbolSize: 5, connectNulls: false,
        data: days.map((d) => d.acwr), lineStyle: { width: 2, color: ACWR_LINE_COLOR }, itemStyle: { color: ACWR_LINE_COLOR },
        markArea: {
          silent: true,
          label: zoneLabel(false),
          data: ACWR_ZONES.map((z) => [
            {
              yAxis: z.from, name: z.label,
              itemStyle: { color: z.fill, borderColor: z.emphasize ? 'rgba(23,121,74,0.30)' : 'transparent', borderWidth: z.emphasize ? 1 : 0 },
              label: z.emphasize ? zoneLabel(true) : undefined,
            },
            { yAxis: z.to },
          ]),
        } as never,
      },
    ],
  })

  const latest = days.length > 0 ? days[days.length - 1] : null
  const trainedDays = days.filter((d) => d.total > 0).length
  const weekly = useMemo(() => days.slice(-7).reduce((a, d) => a + d.total, 0), [days])
  const modalTotals = useMemo(() => {
    let hrss = 0, iwvl = 0
    const efs: number[] = []
    for (const d of days) {
      if (d.hrss_load != null) hrss += d.hrss_load
      if (d.iwvl_load != null) iwvl += stdIwvl(d.iwvl_load)
      if (d.aerobic_efficiency != null) efs.push(d.aerobic_efficiency)
    }
    return { hrss, iwvl, avgEf: efs.length ? efs.reduce((s, v) => s + v, 0) / efs.length : null, efCount: efs.length }
  }, [days])

  const hr = series.data?.hr_params
  const summaryMetrics = latest ? [
    { label: '单轨 ACWR (7/42)', value: latest.acwr == null ? '—' : latest.acwr.toFixed(2), unit: latest.acwr == null ? '不可计算' : latest.acwr_uncertain ? `${stateLabel(latest.acwr_state)} · 样本不足(<14d)` : stateLabel(latest.acwr_state) },
    { label: '体能 CTL / ATL / TSB', value: `${(latest.ctl_42d ?? 0).toFixed(1)} / ${(latest.atl_7d ?? 0).toFixed(1)}`, unit: `TSB ${(latest.tsb_42d ?? 0) >= 0 ? '+' : ''}${(latest.tsb_42d ?? 0).toFixed(1)}` },
    { label: '今日 / 近 7 天负荷', value: `${latest.total.toFixed(1)} / ${weekly.toFixed(0)}`, unit: '分' },
    { label: '区间 HRSS / 力量标准分', value: `${modalTotals.hrss.toFixed(0)} / ${modalTotals.iwvl.toFixed(0)}`, unit: '有氧 / 力量(IWVL)' },
    { label: '有氧效率 EF 均值', value: modalTotals.avgEf == null ? '—' : modalTotals.avgEf.toFixed(3), unit: modalTotals.efCount > 0 ? `${modalTotals.efCount} 次跑` : '无样本' },
    { label: 'Foster 单一性 / 压力', value: latest.monotony_7d == null ? '—' : latest.monotony_7d.toFixed(2), unit: latest.weekly_strain == null ? `${trainedDays}/${days.length} 天` : `Strain ${latest.weekly_strain.toFixed(0)}` },
  ] : []

  return (
    <section id="load" className="space-y-[var(--hs-gap)] pt-2">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>训练负荷与 ACWR</h2>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            左轴 = 负荷标准分 / CTL(42d) / ATL(7d) / TSB · 右轴 = EWMA ACWR（τ=7/42）
          </p>
        </div>
        <DateRangeBar idPrefix="load" from={from} to={to} onChange={(f, t) => { setFrom(f); setTo(t) }} presets={LOAD_PRESETS} />
      </header>

      {series.isLoading && <div className="hs-card hs-skeleton h-32" />}
      {seriesErr && (
        <div className="hs-card">
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>读取失败：[{seriesErr.code}] {seriesErr.message}</p>
          <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>可先缩小日期范围后重试；若仍失败，请在运维台检查数据同步状态。</p>
        </div>
      )}

      {latest && (
        <div className="space-y-2">
          <div className="grid gap-[var(--hs-gap-sm)] sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
            {summaryMetrics.map((m) => <Metric key={m.label} {...m} size="md" />)}
          </div>
          {latest.monotony_7d != null && latest.monotony_7d >= 2.0 && (
            <div className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]" style={{ borderColor: 'var(--hs-p2)', background: 'var(--hs-p2-soft)', color: 'var(--hs-p2)' }}>
              Foster 周单一性告警：当前 7 日 Monotony = {latest.monotony_7d.toFixed(2)}（≥ 2.0），建议插入主动恢复日或降低负荷波动。
            </div>
          )}
        </div>
      )}

      <Section
        title="逐日负荷、TSB 与 ACWR"
        hint={`${from} ~ ${to} · 柱状图支持按运动类型或跨模态 HRSS/IWVL 拆解`}
        right={
          <div className="flex gap-1 rounded-[var(--hs-r-sm)] border p-0.5" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
            {([['by_sport', '按运动类型'], ['cross_modal', 'HRSS vs IWVL']] as const).map(([k, lbl]) => (
              <button key={k} type="button" className={`hs-btn ${barMode === k ? 'hs-btn-active' : 'border-transparent bg-transparent'}`} onClick={() => setBarMode(k)}>{lbl}</button>
            ))}
          </div>
        }
      >
        <Chart option={option} height={380} />
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5">
          {ACWR_ZONES.map((z) => (
            <span key={z.key} className="inline-flex items-center gap-1.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
              <span className="h-2.5 w-2.5 rounded-[2px]" style={{ background: z.fill, border: `1px solid ${z.fg}66` }} />
              {z.label}
            </span>
          ))}
        </div>
        <p className="mt-2 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
          无训练日照常计 0（EWMA 按 0 参与）；慢性 EWMA 为 0 时 ACWR 断线不补值。悬停可查看当日分类型负荷与不可计算原因。
        </p>
      </Section>

      {hr && (
        <Section title="心率参数（Karvonen 五区）" hint={`最大 ${hr.max_hr} · 静息 ${hr.rest_hr} · HRR ${hr.hrr} bpm`}>
          <div className="flex flex-wrap gap-2">
            {(hr.zones ?? []).map((z) => (
              <div key={z.name} className="rounded-[var(--hs-r-sm)] border px-3 py-2" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>{z.name}</div>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>{z.low_bpm}–{z.high_bpm} bpm</div>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>{Math.round(z.low_pct * 100)}–{Math.round(z.high_pct * 100)}% HRR</div>
              </div>
            ))}
          </div>
          <p className="mt-2 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
            负荷模型 v2.0.0：有氧 HRSS（个体 60min@LTHR=100 标尺，逐秒 TRIMP） / 力量 IWVL（Foster sRPE 锚定 R=22,556.8，先标准化再汇总）；单轨 42d CTL / 7d ATL / TSB 与 Foster 单一性监控。
          </p>
        </Section>
      )}
    </section>
  )
}

export default function LoadPage() {
  return <Page className="py-[var(--hs-gap)]"><TrainingLoadSection /></Page>
}
