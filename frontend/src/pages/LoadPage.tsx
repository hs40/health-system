/** 训练负荷与双轨 ACWR：有氧 TRIMP/HRSS + 力量 Volume Load (kg) / 8 模式平衡 + 7:28 ACWR + 42:7 CTL/ATL/TSB。 */
import { useMemo, useState } from 'react'
import type { EChartsOption } from 'echarts'
import type { ApiError } from '../api/client'
import { baseChartOption, categoryXAxis, Chart, topLegend, valueYAxis } from '../components/ui/Chart'
import { DateRangeBar, Metric, Page, Section } from '../components/ui/layout'
import { useLoadSeries } from '../hooks/reportQueries'
import { addDays, todayISO } from '../lib/date'
import { sportColor, sportLabel, sportRank } from '../lib/sports'
import { ACWR_LINE_COLOR, ACWR_ZONES, STRENGTH_ACWR_LINE_COLOR } from '../lib/acwr'

const VERIFY_LABELS: Record<string, string> = {
  insufficient: '可比性未验证（样本不足）',
  unregistered: '无专属公式，可比性待验证',
}
const PATTERN_LABELS: Record<string, string> = {
  horizontal_push: '水平推',
  horizontal_pull: '水平拉',
  vertical_push: '垂直推',
  vertical_pull: '垂直拉',
  knee_dominant: '膝主导',
  hip_dominant: '髋主导',
  core_linear: '核心线性',
  core_lateral_rotary: '核心旋转/侧屈',
}
const LOAD_PRESETS = [
  { label: '近 7 天', days: 6 },
  { label: '近 42 天', days: 41 },
  { label: '近 90 天', days: 89 },
] as const

const stateLabel = (state?: string | null) =>
  ACWR_ZONES.find((z) => z.key === state)?.short ?? state ?? '—'

const mkBar = (name: string, color: string, data: number[]) => ({
  name,
  type: 'bar' as const,
  stack: 'load',
  barMaxWidth: 22,
  itemStyle: { color, borderColor: 'rgba(255,255,255,0.85)', borderWidth: 1 },
  emphasis: { focus: 'series' as const },
  data,
})

const mkMetricLine = (name: string, color: string, data: (number | null)[], dashed = false) => ({
  name,
  type: 'line' as const,
  yAxisIndex: 0,
  smooth: true,
  symbol: 'none',
  connectNulls: false,
  data,
  lineStyle: { width: dashed ? 1.8 : 2, ...(dashed ? { type: 'dashed' as const } : {}), color },
  itemStyle: { color },
})

const zoneLabel = (emphasize?: boolean) => ({
  show: true,
  position: 'insideRight' as const,
  offset: [-6, 0],
  borderRadius: 3,
  formatter: (p: { name?: string }) => p.name ?? '',
  ...(emphasize
    ? { fontSize: 10, fontWeight: 700, color: '#17794a', backgroundColor: 'rgba(255,255,255,0.88)', padding: [2, 5] }
    : { fontSize: 9, color: '#5b6673', backgroundColor: 'rgba(255,255,255,0.78)', padding: [2, 4] }),
})

export function TrainingLoadSection() {
  const [from, setFrom] = useState(() => addDays(todayISO(), -41))
  const [to, setTo] = useState(() => todayISO())
  const [barMode, setBarMode] = useState<'by_sport' | 'dual_track'>('by_sport')

  const series = useLoadSeries(from, to)
  const seriesErr = series.error as ApiError | null
  const days = series.data?.days ?? []
  const vlK = series.data?.vl_to_hrss_k
  const vlRef = series.data?.vl_ref_kg

  const sports = useMemo(
    () =>
      [...new Set(days.flatMap((d) => Object.keys(d.by_sport ?? {})))].sort(
        (a, b) => sportRank(a) - sportRank(b) || a.localeCompare(b),
      ),
    [days],
  )

  const barSeries =
    barMode === 'dual_track'
      ? [
          mkBar('有氧 HRSS', '#FF5A1F', days.map((d) => d.aerobic_hrss ?? d.hrss_load ?? 0)),
          mkBar(
            vlK ? '力量标定等价分' : '力量 (吨位÷100 示意)',
            '#7C3AED',
            days.map((d) => {
              const vl = d.strength_volume_load_kg ?? 0
              return vlK && vlK > 0 ? Math.round(vl * vlK * 10) / 10 : Math.round((vl / 100) * 10) / 10
            }),
          ),
        ]
      : sports.map((sp) => mkBar(sportLabel(sp), sportColor(sp), days.map((d) => d.by_sport?.[sp] ?? 0)))

  const option: EChartsOption = baseChartOption({
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params: unknown) => {
        const list = (Array.isArray(params) ? params : [params]) as {
          axisValue?: string
          seriesName?: string
          value?: number | null
          marker?: string
        }[]
        if (list.length === 0) return ''
        const date = list[0].axisValue ?? ''
        const day = days.find((d) => d.date === date)
        const lines = [`<b>${date}</b>`]
        for (const p of list) {
          if (p.seriesName === '有氧/综合 ACWR' || p.seriesName === '力量 ACWR') {
            lines.push(p.value == null ? `${p.seriesName}：不可计算` : `${p.marker ?? ''}${p.seriesName}：${Number(p.value).toFixed(3)}`)
          } else if (p.value) {
            lines.push(`${p.marker ?? ''}${p.seriesName}：${Number(p.value).toFixed(1)}`)
          }
        }
        if (day && (day.aerobic_hrss != null || day.aerobic_trimp != null)) {
          lines.push(
            `有氧轨：HRSS ${(day.aerobic_hrss ?? 0).toFixed(1)} · TRIMP ${(day.aerobic_trimp ?? 0).toFixed(1)}` +
              (day.aerobic_rtss != null ? ` · rTSS ${day.aerobic_rtss.toFixed(1)}` : ''),
          )
        }
        if (day && day.strength_volume_load_kg != null) {
          lines.push(
            `力量轨：Volume Load ${Math.round(day.strength_volume_load_kg)} kg` +
              (day.strength_effective_sets != null ? ` · 有效硬组 ${day.strength_effective_sets}` : ''),
          )
        }
        if (day?.aerobic_acwr_28d != null || day?.strength_acwr_28d != null) {
          lines.push(
            `7:28 ACWR：有氧 ${day.aerobic_acwr_28d?.toFixed(2) ?? '—'}（${stateLabel(day.aerobic_acwr_zone)}）· 力量 ${day.strength_acwr_28d?.toFixed(2) ?? '—'}（${stateLabel(day.strength_acwr_zone)}）`,
          )
        }
        if (day?.activity_temp_c != null || day?.activity_altitude_m != null) {
          lines.push(
            `实测环境：${day.activity_temp_c != null ? `${day.activity_temp_c.toFixed(1)}°C` : '—'}` +
              (day.activity_altitude_m != null ? ` · 海拔 ${Math.round(day.activity_altitude_m)}m` : ''),
          )
        }
        if (day?.aerobic_efficiency != null) lines.push(`有氧效率 EF：${day.aerobic_efficiency.toFixed(3)}`)
        const escapeHtml = (s: string) =>
          s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;')
        for (const nc of day?.not_computable ?? [])
          lines.push(`<span style="color:#b91c1c">不可计算：${escapeHtml(sportLabel(nc.sport ?? '?'))}${nc.reason ? `（${escapeHtml(nc.reason)}）` : ''}</span>`)
        for (const [sport, status] of Object.entries(day?.unverified_sports ?? {}))
          lines.push(`<span style="color:#92400e">${escapeHtml(sportLabel(sport))}：${escapeHtml(VERIFY_LABELS[status] ?? status)}</span>`)
        if (day?.acwr_note) lines.push(`<span style="color:#92400e">${escapeHtml(day.acwr_note)}</span>`)
        return lines.join('<br/>')
      },
    },
    legend: topLegend({ textStyle: { fontSize: 11, color: '#6b7684' } }),
    grid: { left: 46, right: 58, top: 40, bottom: 44, containLabel: false },
    xAxis: categoryXAxis(days.map((d) => d.date), {
      axisLine: { lineStyle: { color: '#e3e7ec' } },
      axisLabel: { fontSize: 10, rotate: 30, color: '#6b7684' },
    }),
    yAxis: [
      valueYAxis('负荷', {
        max: (v: { max: number }) => Math.max(10, Math.ceil(v.max * 1.15)),
        scale: true,
        splitLine: { lineStyle: { color: '#eef1f5' } },
      }),
      valueYAxis('ACWR', { min: 0, max: 2.3, splitLine: { show: false } }),
    ],
    series: [
      ...barSeries,
      mkMetricLine('CTL (42d)', '#2563EB', days.map((d) => d.ctl_42d ?? null)),
      mkMetricLine('ATL (7d)', '#FF5A1F', days.map((d) => d.atl_7d ?? null), true),
      mkMetricLine('TSB (42d)', '#10B981', days.map((d) => d.tsb_42d ?? null)),
      {
        name: '有氧/综合 ACWR',
        type: 'line',
        yAxisIndex: 1,
        smooth: false,
        symbolSize: 5,
        connectNulls: false,
        data: days.map((d) => d.aerobic_acwr_28d ?? d.acwr),
        lineStyle: { width: 2, color: ACWR_LINE_COLOR },
        itemStyle: { color: ACWR_LINE_COLOR },
        markArea: {
          silent: true,
          label: zoneLabel(false),
          data: ACWR_ZONES.map((z) => [
            {
              yAxis: z.from,
              name: z.label,
              itemStyle: {
                color: z.fill,
                borderColor: z.emphasize ? 'rgba(23,121,74,0.30)' : 'transparent',
                borderWidth: z.emphasize ? 1 : 0,
              },
              label: z.emphasize ? zoneLabel(true) : undefined,
            },
            { yAxis: z.to },
          ]),
        } as never,
      },
      {
        name: '力量 ACWR',
        type: 'line',
        yAxisIndex: 1,
        smooth: false,
        symbolSize: 4,
        connectNulls: false,
        data: days.map((d) => d.strength_acwr_28d ?? null),
        lineStyle: { width: 1.6, type: 'dashed', color: STRENGTH_ACWR_LINE_COLOR },
        itemStyle: { color: STRENGTH_ACWR_LINE_COLOR },
      },
    ],
  })

  const latest = days.length > 0 ? days[days.length - 1] : null
  const trainedDays = days.filter((d) => d.total > 0 || (d.strength_volume_load_kg ?? 0) > 0).length
  const weekly = useMemo(() => days.slice(-7).reduce((a, d) => a + (d.combined_calibrated_load ?? d.total), 0), [days])

  const modalTotals = useMemo(() => {
    let hrss = 0
    let vlKg = 0
    let effSets = 0
    const efs: number[] = []
    const patternTotals: Record<string, number> = {}
    for (const d of days) {
      if (d.aerobic_hrss != null || d.hrss_load != null) hrss += d.aerobic_hrss ?? d.hrss_load ?? 0
      if (d.strength_volume_load_kg != null) vlKg += d.strength_volume_load_kg
      if (d.strength_effective_sets != null) effSets += d.strength_effective_sets
      if (d.aerobic_efficiency != null) efs.push(d.aerobic_efficiency)
      for (const [k, v] of Object.entries(d.strength_pattern_sets ?? {})) {
        patternTotals[k] = (patternTotals[k] ?? 0) + Number(v ?? 0)
      }
    }
    return {
      hrss,
      vlKg,
      effSets,
      avgEf: efs.length ? efs.reduce((s, v) => s + v, 0) / efs.length : null,
      efCount: efs.length,
      patternTotals,
    }
  }, [days])

  const hr = series.data?.hr_params
  const summaryMetrics = latest
    ? [
        {
          label: '有氧 / 力量 ACWR (7:28)',
          value: `${(latest.aerobic_acwr_28d ?? latest.acwr) == null ? '—' : (latest.aerobic_acwr_28d ?? latest.acwr)!.toFixed(2)} / ${latest.strength_acwr_28d == null ? '—' : latest.strength_acwr_28d.toFixed(2)}`,
          unit: `${stateLabel(latest.aerobic_acwr_zone ?? latest.acwr_state)} · ${stateLabel(latest.strength_acwr_zone)}`,
        },
        {
          label: '体能 CTL / ATL / TSB',
          value: `${(latest.ctl_42d ?? 0).toFixed(1)} / ${(latest.atl_7d ?? 0).toFixed(1)}`,
          unit: `TSB ${(latest.tsb_42d ?? 0) >= 0 ? '+' : ''}${(latest.tsb_42d ?? 0).toFixed(1)}`,
        },
        {
          label: '今日 / 近 7 天综合负荷',
          value: `${(latest.combined_calibrated_load ?? latest.total).toFixed(1)} / ${weekly.toFixed(0)}`,
          unit: vlK ? `个人标定 k=${vlK.toFixed(4)}` : '未标定 VL 常数',
        },
        {
          label: '区间有氧 HRSS',
          value: modalTotals.hrss.toFixed(0),
          unit: modalTotals.avgEf == null ? '60min@LTHR=100' : `EF ${modalTotals.avgEf.toFixed(3)} (${modalTotals.efCount}次)`,
        },
        {
          label: '区间力量总吨位 / 硬组',
          value: `${Math.round(modalTotals.vlKg).toLocaleString()} kg`,
          unit: `有效硬组 ${modalTotals.effSets.toFixed(0)} · 7d ${Math.round(latest.strength_volume_7d_kg ?? 0)} kg`,
        },
        {
          label: 'Foster 单一性 / CV%',
          value: latest.monotony_7d == null ? '—' : latest.monotony_7d.toFixed(2),
          unit: `${trainedDays}/${days.length} 天${latest.aerobic_cv_pct != null ? ` · CV ${latest.aerobic_cv_pct.toFixed(1)}%` : ''}`,
        },
      ]
    : []

  const patternEntries = Object.entries(modalTotals.patternTotals).filter(([, v]) => v > 0)

  return (
    <section id="load" className="space-y-[var(--hs-gap)] pt-2">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>
            双轨训练负荷与 ACWR
          </h2>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            左轴 = 有氧 HRSS / 力量标定负荷 / CTL(42d) / ATL(7d) / TSB · 右轴 = 7:28 EWMA 双轨 ACWR（5 档风控）
          </p>
        </div>
        <DateRangeBar
          idPrefix="load"
          from={from}
          to={to}
          onChange={(f, t) => {
            setFrom(f)
            setTo(t)
          }}
          presets={LOAD_PRESETS}
        />
      </header>

      {series.isLoading && <div className="hs-card hs-skeleton h-32" />}
      {seriesErr && (
        <div className="hs-card">
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
            读取失败：[{seriesErr.code}] {seriesErr.message}
          </p>
          <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
            可先缩小日期范围后重试；若仍失败，请在运维台检查数据同步状态。
          </p>
        </div>
      )}

      {latest && (
        <div className="space-y-2">
          <div className="grid gap-[var(--hs-gap-sm)] sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
            {summaryMetrics.map((m) => (
              <Metric key={m.label} {...m} size="md" />
            ))}
          </div>
          {latest.monotony_7d != null && latest.monotony_7d >= 2.0 && (
            <div
              className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
              style={{ borderColor: 'var(--hs-p2)', background: 'var(--hs-p2-soft)', color: 'var(--hs-p2)' }}
            >
              Foster 周单一性告警：当前 7 日 Monotony = {latest.monotony_7d.toFixed(2)}（≥ 2.0），建议插入主动恢复日或降低负荷波动。
            </div>
          )}
        </div>
      )}

      <Section
        title="双轨负荷、TSB 与 7:28 ACWR"
        hint={`${from} ~ ${to} · 支持按运动类型或有氧/力量双轨拆解`}
        right={
          <div
            className="flex gap-1 rounded-[var(--hs-r-sm)] border p-0.5"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
          >
            {([
              ['by_sport', '按运动类型'],
              ['dual_track', '有氧 vs 力量双轨'],
            ] as const).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`hs-btn ${barMode === k ? 'hs-btn-active' : 'border-transparent bg-transparent'}`}
                onClick={() => setBarMode(k)}
              >
                {lbl}
              </button>
            ))}
          </div>
        }
      >
        <Chart option={option} height={380} />
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5">
          {ACWR_ZONES.map((z) => (
            <span
              key={z.key}
              className="inline-flex items-center gap-1.5 text-[var(--hs-fs-micro)]"
              style={{ color: 'var(--hs-ink-3)' }}
            >
              <span
                className="h-2.5 w-2.5 rounded-[2px]"
                style={{ background: z.fill, border: `1px solid ${z.fg}66` }}
              />
              {z.label}
            </span>
          ))}
        </div>
        <p className="mt-2 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
          有氧轨使用逐秒 Banister TRIMP (Morton 1990) 锚定 HRSS（60min@LTHR=100），力量轨使用总吨位 Volume Load (kg) 独立跑 7:28 EWMA ACWR；
          {vlK ? `已加载个人 VL↔HRSS 标定常数 k=${vlK.toFixed(5)}（等价参考 ${vlRef ?? '—'} kg = 50 HRSS）。` : '运行 calibrate_vl_cli --apply 后可展示个人标定综合负荷。'}
        </p>
      </Section>

      {patternEntries.length > 0 && (
        <Section title="Contreras 8 大动作模式分布（区间有效硬组数）" hint="用于 >2:1 拮抗失衡审计">
          <div className="grid gap-2 sm:grid-cols-2 md:grid-cols-4">
            {patternEntries.map(([k, v]) => (
              <div
                key={k}
                className="rounded-[var(--hs-r-sm)] border px-3 py-2"
                style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
              >
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                  {PATTERN_LABELS[k] ?? k}
                </div>
                <div className="text-[var(--hs-fs-h3)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
                  {v.toFixed(1)} 组
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}

      {hr && (
        <Section
          title="心率参数（Karvonen 五区）"
          hint={`最大 ${hr.max_hr} · 静息 ${hr.rest_hr} · HRR ${hr.hrr} bpm`}
        >
          <div className="flex flex-wrap gap-2">
            {(hr.zones ?? []).map((z) => (
              <div
                key={z.name}
                className="rounded-[var(--hs-r-sm)] border px-3 py-2"
                style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
              >
                <div className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
                  {z.name}
                </div>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
                  {z.low_bpm}–{z.high_bpm} bpm
                </div>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                  {Math.round(z.low_pct * 100)}–{Math.round(z.high_pct * 100)}% HRR
                </div>
              </div>
            ))}
          </div>
          <p className="mt-2 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
            负荷模型 v3.0.0：有氧 HRSS（个体 60min@LTHR=100 标尺，逐秒 TRIMP） / 力量 Volume Load (kg，含单侧双倍与自重系数)；双轨 7:28 EWMA ACWR（5 档）与 42:7 CTL/ATL/TSB + Foster 单一性监控。
          </p>
        </Section>
      )}
    </section>
  )
}

export default function LoadPage() {
  return (
    <Page className="py-[var(--hs-gap)]">
      <TrainingLoadSection />
    </Page>
  )
}
