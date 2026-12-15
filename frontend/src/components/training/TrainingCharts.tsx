/** 运动训练详情图表（三期 §8.1 / §8.4，Q8 / Q12）。 */
import { useMemo } from 'react'
import type { EChartsOption } from 'echarts'
import { baseChartOption, categoryXAxis, Chart, CHART_COLORS, valueYAxis } from '../ui/Chart'
import { fmtDurationClock } from '../../lib/date'
import type { ExerciseDetailInfo, HrDataState, HrPoint, HrZoneStats, StrengthTimeline } from '../../api/training'

const hrEmptyText = (state: HrDataState) =>
  state === 'fit_missing'
    ? '逐秒心率明细未同步：缺少该活动的 FIT 数据文件，请在 NAS 上补齐 data/raw/garmin/fit_jsonl/ 后重试'
    : state === 'no_hr_samples'
      ? '本次运动未记录逐秒心率'
      : '本次无逐秒心率数据'

export function HrZoneChart({ stats, state }: { stats: HrZoneStats; state: HrDataState }) {
  const option = useMemo<EChartsOption>(
    () =>
      baseChartOption({
        grid: { left: 8, right: 76, top: 10, bottom: 8, containLabel: true },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v) => (typeof v === 'number' ? fmtDurationClock(v) : String(v ?? '—')) },
        xAxis: valueYAxis('时长', { axisLabel: { color: CHART_COLORS.ink3, fontSize: 10, formatter: (v: number) => fmtDurationClock(v) } }),
        yAxis: categoryXAxis((stats.zones ?? []).map((z) => `${z.name} ${z.low_bpm}–${z.high_bpm}`), { axisLabel: { color: CHART_COLORS.ink3, fontSize: 11 } }),
        series: [{
          type: 'bar',
          data: (stats.zones ?? []).map((z) => z.seconds),
          barWidth: '58%',
          itemStyle: { color: CHART_COLORS.accent, borderRadius: [0, 4, 4, 0] },
          label: {
            show: true,
            position: 'right',
            color: CHART_COLORS.ink3,
            fontSize: 10,
            formatter: (p: { value?: unknown }) => { const v = Number(p.value ?? 0); return v >= 60 ? fmtDurationClock(v) : `${Math.round(v)}s` },
          },
        }],
      }),
    [stats],
  )
  return <Chart option={option} height={200} empty={state !== 'ok'} emptyText={hrEmptyText(state)} />
}

export function HrSeriesChart({ points, state }: { points: HrPoint[]; state: HrDataState }) {
  const option = useMemo<EChartsOption>(
    () => {
      let t0: number | null = null
      for (const pt of points) {
        if (pt.t) {
          const ms = Date.parse(pt.t)
          if (Number.isFinite(ms)) {
            t0 = ms
            break
          }
        }
      }
      const xVals = points.map((pt, i) => {
        if (t0 !== null && pt.t) {
          const ms = Date.parse(pt.t)
          if (Number.isFinite(ms)) return Math.max(0, Math.round((ms - t0) / 1000))
        }
        return i
      })
      return baseChartOption({
        grid: { left: 8, right: 44, top: 16, bottom: 8, containLabel: true },
        tooltip: {
          trigger: 'axis',
          formatter: (params: unknown) => {
            const p = (Array.isArray(params) ? params[0] : params) as { axisValue?: string; data?: number | null } | undefined
            return p ? `用时 ${fmtDurationClock(Number(p.axisValue ?? 0))}<br/>心率：<b>${p.data != null ? `${p.data} bpm` : '缺失'}</b>` : ''
          },
        },
        xAxis: categoryXAxis(xVals, {
          name: '用时',
          nameTextStyle: { color: CHART_COLORS.ink3, fontSize: 10 },
          axisLabel: { color: CHART_COLORS.ink3, fontSize: 10, interval: Math.max(0, Math.floor(points.length / 6)), formatter: (v: string) => fmtDurationClock(Number(v)) },
          boundaryGap: false,
        }),
        yAxis: valueYAxis('bpm'),
        series: [{
          type: 'line',
          data: points.map((p) => p.hr),
          sampling: 'lttb' as const,
          connectNulls: false,
          showSymbol: false,
          lineStyle: { color: CHART_COLORS.accent, width: 2 },
          areaStyle: { color: CHART_COLORS.accentSoft },
        }],
      })
    },
    [points],
  )
  return <Chart option={option} height={220} empty={state !== 'ok'} emptyText={hrEmptyText(state)} />
}

export function SegmentExerciseContent({
  seg,
  exerciseDetails,
  onSelectExercise,
}: {
  seg: { kind?: string | null; key?: string | null; name_zh?: string | null; reps?: number | null; duration_sec?: number | null; weight_kg?: number | null }
  exerciseDetails?: Record<string, ExerciseDetailInfo>
  onSelectExercise?: (key: string) => void
}) {
  if (seg.kind === 'rest') return <span style={{ color: 'var(--hs-ink-4)' }}>休息 {seg.duration_sec} 秒</span>
  const hasDetail = Boolean(seg.key && exerciseDetails?.[seg.key] && onSelectExercise)
  return (
    <span style={{ color: 'var(--hs-ink)' }}>
      {hasDetail ? (
        <button type="button" className="font-bold underline decoration-dotted underline-offset-4 transition-opacity hover:opacity-80" style={{ color: 'var(--hs-ink)' }} onClick={() => onSelectExercise!(seg.key!)} title="点击查看动作解析、肌群与示意图">
          {seg.name_zh}
        </button>
      ) : (
        <b>{seg.name_zh}</b>
      )}
      {seg.reps != null && seg.reps > 0 ? ` ${seg.reps} 次` : seg.duration_sec && seg.duration_sec > 0 ? ` 等长保持 ${seg.duration_sec} 秒` : ''}
      {seg.weight_kg != null && ` · ${seg.weight_kg} kg`}
      {seg.reps != null && seg.reps > 0 && <span className="ml-1.5" style={{ color: 'var(--hs-ink-4)' }}>{seg.duration_sec} 秒</span>}
      {seg.key && exerciseDetails?.[seg.key]?.has_detail && onSelectExercise && (
        <button type="button" className="ml-2 rounded px-1.5 py-0.5 text-[var(--hs-fs-micro)]" style={{ background: 'var(--hs-surface-2)', color: 'var(--hs-accent)' }} onClick={() => onSelectExercise(seg.key!)}>
          解析
        </button>
      )}
    </span>
  )
}

export function StrengthTimelineView({
  timeline,
  exerciseDetails,
  onSelectExercise,
}: {
  timeline: StrengthTimeline
  exerciseDetails?: Record<string, ExerciseDetailInfo>
  onSelectExercise?: (key: string) => void
}) {
  const segments = timeline.segments ?? []
  return (
    <div className="space-y-3">
      <div className="flex h-9 w-full overflow-hidden rounded-[var(--hs-r-sm)] border" style={{ borderColor: 'var(--hs-border)' }}>
        {segments.map((seg, i) => (
          <div
            key={i}
            className="min-w-[2px]"
            style={{ flex: Math.max(1, seg.duration_sec), background: seg.kind === 'rest' ? 'var(--hs-border)' : 'var(--hs-accent-soft)', borderRight: '1px solid var(--hs-surface)' }}
            title={seg.kind === 'rest' ? `休息 ${seg.duration_sec} 秒` : `${seg.name_zh ?? ''} ${seg.duration_sec} 秒`}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
        <span>总运动时间 <b style={{ color: 'var(--hs-ink)' }}>{timeline.active_seconds}</b> 秒</span>
        <span>总休息时间 <b style={{ color: 'var(--hs-ink)' }}>{timeline.rest_seconds}</b> 秒</span>
        <span>正式训练动作 <b style={{ color: 'var(--hs-ink)' }}>{timeline.formal_exercise_count}</b> 个</span>
      </div>
      <ul className="space-y-1.5">
        {segments.map((seg, i) => (
          <li key={i} className="flex items-baseline gap-2 text-[var(--hs-fs-small)]">
            <span className="inline-block h-2 w-2 shrink-0 rounded-sm" style={{ background: seg.kind === 'rest' ? 'var(--hs-border-strong)' : 'var(--hs-accent)' }} aria-hidden />
            <SegmentExerciseContent seg={seg} exerciseDetails={exerciseDetails} onSelectExercise={onSelectExercise} />
          </li>
        ))}
      </ul>
    </div>
  )
}
