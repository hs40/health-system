/** 报告页公共展示块：趋势图、目标进展、温和警示与负荷数据点浮层构造。 */
import type { EChartsOption } from 'echarts'
import type { LoadSeriesDay } from '../../api/types'
import { baseChartOption, categoryXAxis, Chart, CHART_COLORS, topLegend, valueYAxis, withAlpha, type ChartPoint } from '../ui/Chart'
import { Metric } from '../ui/layout'
import type { PointDetail } from '../ui/PointPopover'
import { GOAL_NAMES, GOAL_ORDER, type GoalKey, type GoalProgress } from '../../lib/reports'
import { sportColor, sportLabel, sportRank } from '../../lib/sports'
import { ACWR_LINE_COLOR } from '../../lib/acwr'

export interface SeriesDay {
  date: string
  total?: number | null
  acwr?: number | null
  acwr_state?: string | null
  by_sport?: Record<string, number>
  [k: string]: unknown
}

export const ACWR_STATE_LABEL: Record<string, string> = {
  undertraining: '偏低（不足）',
  sweet_spot: '适宜区间',
  caution: '注意区',
  yellow_flag: '黄旗预警',
  red_flag: '红旗拦截',
  elevated: '偏高',
  danger: '过高',
  not_available: '不可计算',
}

export function buildLoadPointDetail(hit: LoadSeriesDay, mode: 'daily' | 'weekly' | 'monthly'): PointDetail {
  const acwrText = hit.acwr != null ? Number(hit.acwr).toFixed(2) : '不可计算'
  const stateText = ACWR_STATE_LABEL[hit.acwr_state] ?? hit.acwr_state
  const sportRows = Object.entries(hit.by_sport ?? {}).map(([k, v]) => ({
    label: k === 'rest' ? '休息' : (sportLabel(k) ?? k),
    value: String(v),
  }))
  if (mode === 'monthly') {
    return { title: hit.date, subtitle: `总负荷 ${hit.total ?? 0} · ACWR ${acwrText}`, rows: sportRows, note: stateText ?? '' }
  }
  if (mode === 'weekly') {
    return {
      title: hit.date,
      subtitle: `总负荷 ${hit.total ?? 0}`,
      rows: [{ label: 'ACWR', value: acwrText }, { label: '状态', value: stateText }, ...sportRows],
      note: hit.acwr_note ?? 'ACWR 由历史负荷 EWMA 回算，不可计算时不伪造数值。',
    }
  }
  return {
    title: `${hit.date} 训练负荷`,
    subtitle: `ACWR ${acwrText}${hit.acwr_state ? ` · ${stateText}` : ''}`,
    rows: [
      { label: '当日总负荷', value: hit.total != null ? Number(hit.total).toFixed(2) : '0.00' },
      ...sportRows,
      ...(hit.not_computable?.length ? [{ label: '不可计算活动', value: `${hit.not_computable.length} 项` }] : []),
    ],
    note: hit.acwr_note ?? '负荷为标准化分值之和，ACWR 用 EWMA（急 7 / 慢 28）回算；未验证可比性的运动类型会单独标注。',
  }
}

export function LoadAcwrChart({ days, height, onPointClick }: { days: SeriesDay[]; height?: number; onPointClick?: (p: ChartPoint) => void }) {
  const sports = [...new Set(days.flatMap((d) => Object.keys(d.by_sport ?? {})))].sort(
    (a, b) => sportRank(a) - sportRank(b) || a.localeCompare(b),
  )
  const option: EChartsOption = baseChartOption({
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v) => (typeof v === 'number' ? v.toFixed(2) : String(v ?? '—')) },
    legend: topLegend(),
    grid: { left: 8, right: 16, top: 36, bottom: 8, containLabel: true },
    xAxis: categoryXAxis(days.map((d) => d.date.slice(5))),
    yAxis: [
      valueYAxis('负荷', { max: (v: { max: number }) => Math.max(10, Math.ceil(v.max * 1.18)) }),
      valueYAxis('ACWR', { min: 0, max: 2, splitLine: { show: false } }),
    ],
    series: [
      ...sports.map((sp) => ({
        name: sportLabel(sp),
        type: 'bar' as const,
        stack: 'load',
        data: days.map((d) => d.by_sport?.[sp] ?? 0),
        itemStyle: { color: sportColor(sp), borderColor: 'rgba(255,255,255,0.85)', borderWidth: 1 },
        barMaxWidth: 18,
      })),
      {
        name: 'ACWR',
        type: 'line' as const,
        yAxisIndex: 1,
        data: days.map((d) => d.acwr ?? null),
        connectNulls: false,
        symbol: 'circle' as const,
        symbolSize: 6,
        lineStyle: { color: ACWR_LINE_COLOR, width: 2 },
        itemStyle: { color: ACWR_LINE_COLOR },
        markArea: {
          silent: true,
          itemStyle: { color: 'rgba(22,163,74,0.11)', borderColor: 'rgba(22,163,74,0.32)', borderWidth: 1 },
          data: [[{ yAxis: 0.8 }, { yAxis: 1.3 }]] as never,
        },
        markLine: {
          silent: true,
          symbol: 'none',
          label: { fontSize: 9, color: CHART_COLORS.ink3, position: 'insideStartTop' as const },
          lineStyle: { type: 'dashed' as const, color: '#cbd5e1' },
          data: [{ yAxis: 1.5, label: { formatter: '1.5 上限' } }],
        },
      },
    ],
  })
  return <Chart option={option} height={height} onPointClick={onPointClick} empty={days.length === 0} emptyText="该区间没有训练负荷数据" />
}

export function TrendLine({
  points,
  unit,
  color = CHART_COLORS.accent,
  height,
  band,
  onPointClick,
  label,
}: {
  points: { date: string; value: number | null }[]
  unit: string
  color?: string
  height?: number
  band?: { low: number; high: number } | null
  onPointClick?: (p: ChartPoint) => void
  label?: string
}) {
  const option: EChartsOption = baseChartOption({
    tooltip: { trigger: 'axis', valueFormatter: (v) => (typeof v === 'number' ? `${v}${unit}` : '—') },
    grid: { left: 8, right: 12, top: 28, bottom: 4, containLabel: true },
    xAxis: categoryXAxis(points.map((p) => p.date.slice(5))),
    yAxis: valueYAxis(unit, { scale: true }),
    series: [{
      name: label ?? unit,
      type: 'line',
      data: points.map((p) => p.value),
      connectNulls: false,
      smooth: 0.2,
      symbol: 'circle',
      symbolSize: 5,
      lineStyle: { color, width: 2 },
      itemStyle: { color },
      areaStyle: { color: withAlpha(color, 0.07) },
      ...(band ? { markArea: { silent: true, itemStyle: { color: 'rgba(23,121,74,0.08)' }, data: [[{ yAxis: band.low }, { yAxis: band.high }]] as never } } : {}),
    }],
  })
  return <Chart option={option} height={height} onPointClick={onPointClick} empty={points.every((p) => p.value === null)} emptyText="该区间没有该项数据" />
}

export function MultiRecoveryChart({
  rhr,
  hrv,
  secondary,
  height = 280,
}: {
  rhr: { date: string; value: number | null }[]
  hrv: { date: string; value: number | null }[]
  secondary?: { label: string; unit: string; color: string; points: { date: string; value: number | null }[]; min?: number; max?: number }
  height?: number
}) {
  const dates = [...new Set([...rhr, ...hrv, ...(secondary?.points ?? [])].map((p) => p.date))].sort()
  const align = (pts: { date: string; value: number | null }[]) => {
    const m = new Map(pts.map((p) => [p.date, p.value]))
    return dates.map((d) => m.get(d) ?? null)
  }
  const [rhrVals, hrvVals, secVals] = [align(rhr), align(hrv), secondary ? align(secondary.points) : null]
  const mkLine = (name: string, data: (number | null)[], color: string, extra?: Record<string, unknown>) => ({
    name, type: 'line' as const, data, connectNulls: true, smooth: 0.2, symbol: 'circle', symbolSize: 5,
    lineStyle: { color, width: 2 }, itemStyle: { color }, ...extra,
  })
  const leftAxis = valueYAxis('bpm / ms', { scale: true })
  const option: EChartsOption = baseChartOption({
    legend: topLegend({ itemWidth: 12, itemHeight: 8 }),
    grid: { left: 8, right: secondary ? 16 : 12, top: 34, bottom: 4, containLabel: true },
    xAxis: categoryXAxis(dates.map((d) => d.slice(5))),
    yAxis: secondary
      ? [leftAxis, valueYAxis(`${secondary.label} (${secondary.unit})`, { min: secondary.min, max: secondary.max, scale: secondary.min == null && secondary.max == null, splitLine: { show: false } })]
      : leftAxis,
    series: [
      mkLine('静息心率 (bpm)', rhrVals, '#dc2626'),
      mkLine('HRV 夜均 (ms)', hrvVals, '#0284c7'),
      ...(secondary && secVals
        ? [mkLine(`${secondary.label} (${secondary.unit})`, secVals, secondary.color, { yAxisIndex: 1, lineStyle: { color: secondary.color, width: 2, type: 'dashed' as const } })]
        : []),
    ],
  })
  return <Chart option={option} height={height} empty={[...rhrVals, ...hrvVals, ...(secVals ?? [])].every((v) => v == null)} emptyText="该区间没有恢复指标数据" />
}

export function GoalProgressGrid({ goals, compact }: { goals: GoalProgress; compact: boolean }) {
  return (
    <div className={compact ? 'grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5' : 'space-y-2'}>
      {GOAL_ORDER.map((k: GoalKey) => {
        const g = goals[k] ?? (k === 'fatLossMuscle' ? goals['fatLoss'] : undefined)
        if (!g) return null
        const insufficient = g.source === 'insufficient' || g.value === null
        const weightSuffix = typeof g.weight === 'number' && g.weight > 0 ? ` (${Math.round(g.weight * 100)}%)` : ''
        return (
          <Metric
            key={k}
            label={`${GOAL_NAMES[k]}${weightSuffix}`}
            value={insufficient ? '数据不足' : g.value}
            unit={insufficient ? undefined : g.unit}
            delta={g.delta}
            deltaUnit={g.unit}
            goodDirection={g.direction}
            hint={insufficient ? '本期无实测数据' : `基线 ${g.baseline ?? '—'}${g.unit} · ${g.hint}`}
            size="md"
            tone={insufficient ? 'warn' : 'default'}
          />
        )
      })}
    </div>
  )
}

/** 温和警示列表（日报生活日志卡与周报生活日志区共用）。 */
export function GentleAlertList({
  alerts,
  forceWarn,
  fallbackTitle = '温和风险提示',
}: {
  alerts: Array<{ code?: string; level?: string; title?: string; message?: string }>
  forceWarn?: boolean
  fallbackTitle?: string
}) {
  return (
    <>
      {alerts.map((a, idx) => {
        const isWarn = forceWarn || a.level === 'warn' || String(a.code || '').includes('warn')
        return (
          <div
            key={a.code ?? idx}
            role="status"
            className="rounded-[var(--hs-r-sm)] border px-3 py-2.5 text-[var(--hs-fs-small)] leading-relaxed"
            style={{
              borderColor: isWarn ? '#e2a93b' : 'var(--hs-border)',
              background: isWarn ? 'rgba(245, 180, 65, 0.12)' : 'var(--hs-surface-2)',
              color: 'var(--hs-ink-2)',
            }}
          >
            <div className="font-semibold" style={{ color: isWarn ? '#9a6200' : 'var(--hs-ink)' }}>
              {a.title || fallbackTitle}
            </div>
            <p className="mt-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>{a.message ?? ''}</p>
          </div>
        )
      })}
    </>
  )
}
