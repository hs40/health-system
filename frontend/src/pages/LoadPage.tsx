/**
 * 训练负荷与 ACWR（2026-10-24 视觉重构）。
 *
 * 编码规则（单色阶分层）：
 *   负荷柱 = 一个蓝灰色相的三档明度（跑步最深 → 力量 → 室内有氧最浅），
 *   ACWR   = 唯一强调色细线；
 *   四个参考区间只做极淡背景分区，最佳区 0.8–1.3 加重并带描边。
 * 区间标签在带内垂直居中（修复此前标签压在上边界、看起来标错区间的问题）。
 */
import { useMemo, useState } from 'react'
import type { EChartsOption } from 'echarts'
import type { ApiError } from '../api/client'
import { Chart } from '../components/ui/Chart'
import { Metric, Page, Section } from '../components/ui/layout'
import { useLoadSeries } from '../hooks/reportQueries'
import { addDays, todayISO } from '../lib/date'
import { sportColor, sportLabel, sportRank } from '../lib/sports'
import { ACWR_LINE_COLOR, ACWR_ZONES } from '../lib/acwr'

/** 验证状态文案（需求 6.3）：未验证类型照常计分，仅披露状态。 */
const VERIFY_LABELS: Record<string, string> = {
  insufficient: '可比性未验证（样本不足）',
  unregistered: '无专属公式，可比性待验证',
}

const REFERENCE_IWVL_DIVISOR = 225.568

function stdIwvl(raw?: number | null): number {
  if (raw == null || !Number.isFinite(raw)) return 0
  return Math.round((raw / REFERENCE_IWVL_DIVISOR) * 10) / 10
}

function stateLabel(state: string): string {
  return ACWR_ZONES.find((z) => z.key === state)?.short ?? state
}

export function TrainingLoadSection() {
  const [from, setFrom] = useState<string>(addDays(todayISO(), -41))
  const [to, setTo] = useState<string>(todayISO())
  const [barMode, setBarMode] = useState<'by_sport' | 'cross_modal'>('by_sport')

  const series = useLoadSeries(from, to)
  const seriesErr = series.error as ApiError | null

  const days = series.data?.days ?? []
  const dates = useMemo(() => days.map((d) => d.date), [days])

  // 堆叠柱：按训练优先级排序（跑步最深、垫底），颜色深浅才有稳定含义
  const sports = useMemo(() => {
    const set = new Set<string>()
    for (const d of days) Object.keys(d.by_sport ?? {}).forEach((s) => set.add(s))
    return [...set].sort((a, b) => sportRank(a) - sportRank(b) || a.localeCompare(b))
  }, [days])

  const barSeries: EChartsOption['series'] =
    barMode === 'cross_modal'
      ? [
          {
            name: '有氧 HRSS',
            type: 'bar',
            stack: 'load',
            barMaxWidth: 22,
            itemStyle: {
              color: '#FF5A1F',
              borderColor: 'rgba(255,255,255,0.85)',
              borderWidth: 1,
            },
            emphasis: { focus: 'series' },
            data: days.map((d) => d.hrss_load ?? 0),
          },
          {
            name: '力量 IWVL (标准分)',
            type: 'bar',
            stack: 'load',
            barMaxWidth: 22,
            itemStyle: {
              color: '#7C3AED',
              borderColor: 'rgba(255,255,255,0.85)',
              borderWidth: 1,
            },
            emphasis: { focus: 'series' },
            data: days.map((d) => stdIwvl(d.iwvl_load)),
          },
        ]
      : sports.map((sport) => ({
          name: sportLabel(sport),
          type: 'bar',
          stack: 'load',
          barMaxWidth: 22,
          itemStyle: {
            color: sportColor(sport),
            borderColor: 'rgba(255,255,255,0.85)',
            borderWidth: 1,
          },
          emphasis: { focus: 'series' },
          data: days.map((d) => d.by_sport?.[sport] ?? 0),
        }))

  // ACWR 折线 + 单轨 42d CTL / 7d ATL / TSB 曲线
  const acwrSeries: EChartsOption['series'] = [
    ...barSeries,
    {
      name: 'CTL (42d)',
      type: 'line',
      yAxisIndex: 0,
      smooth: true,
      symbol: 'none',
      data: days.map((d) => d.ctl_42d ?? 0),
      lineStyle: { width: 2, color: '#2563EB' },
      itemStyle: { color: '#2563EB' },
    },
    {
      name: 'ATL (7d)',
      type: 'line',
      yAxisIndex: 0,
      smooth: true,
      symbol: 'none',
      data: days.map((d) => d.atl_7d ?? 0),
      lineStyle: { width: 1.8, type: 'dashed', color: '#FF5A1F' },
      itemStyle: { color: '#FF5A1F' },
    },
    {
      name: 'TSB (42d)',
      type: 'line',
      yAxisIndex: 0,
      smooth: true,
      symbol: 'none',
      data: days.map((d) => d.tsb_42d ?? 0),
      lineStyle: { width: 1.8, color: '#10B981' },
      itemStyle: { color: '#10B981' },
    },
    {
      name: 'ACWR',
      type: 'line',
      yAxisIndex: 1,
      smooth: false,
      symbolSize: 5,
      connectNulls: false,
      data: days.map((d) => d.acwr),
      lineStyle: { width: 2, color: ACWR_LINE_COLOR },
      itemStyle: { color: ACWR_LINE_COLOR },
      markArea: {
        silent: true,
        // 标签靠右对齐并留半透明底，避免压在中部高负荷柱子上
        label: {
          show: true,
          position: 'insideRight',
          offset: [-6, 0],
          color: '#5b6673',
          fontSize: 9,
          backgroundColor: 'rgba(255,255,255,0.78)',
          padding: [2, 4],
          borderRadius: 3,
          formatter: (p: { name?: string }) => p.name ?? '',
        },
        data: ACWR_ZONES.map((z) => [
          {
            yAxis: z.from,
            name: z.label,
            itemStyle: {
              color: z.fill,
              borderColor: z.emphasize ? 'rgba(23,121,74,0.30)' : 'transparent',
              borderWidth: z.emphasize ? 1 : 0,
            },
            label: z.emphasize
              ? {
                  show: true,
                  position: 'insideRight',
                  offset: [-6, 0],
                  fontSize: 10,
                  fontWeight: 700,
                  color: '#17794a',
                  backgroundColor: 'rgba(255,255,255,0.88)',
                  padding: [2, 5],
                  borderRadius: 3,
                  formatter: (p: { name?: string }) => p.name ?? '',
                }
              : undefined,
          },
          { yAxis: z.to },
        ]),
      } as never,
    },
  ]

  const option: EChartsOption = {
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
          if (p.seriesName === 'ACWR') {
            lines.push(
              p.value === null || p.value === undefined
                ? 'ACWR：不可计算'
                : `ACWR：${Number(p.value).toFixed(3)}（${stateLabel(day?.acwr_state ?? '')}）`,
            )
          } else if (p.value) {
            lines.push(`${p.marker ?? ''}${p.seriesName}：${Number(p.value).toFixed(1)}`)
          }
        }
        if (day && day.total > 0) lines.push(`<b>合计：${day.total.toFixed(1)}</b>`)
        if (day && (day.hrss_load != null || day.iwvl_load != null)) {
          lines.push(
            `跨模态标准分：HRSS ${day.hrss_load != null ? day.hrss_load.toFixed(1) : '—'} · 力量 ${stdIwvl(day.iwvl_load).toFixed(1)}（原始 IWVL ${day.iwvl_load != null ? Math.round(day.iwvl_load) : '—'}）`,
          )
        }
        if (day && day.aerobic_efficiency != null) {
          lines.push(`有氧效率 EF：${day.aerobic_efficiency.toFixed(3)}`)
        }
        // 需求 4.5：不可计算活动逐日披露原因，不静默丢弃
        for (const nc of day?.not_computable ?? []) {
          lines.push(
            `<span style="color:#b91c1c">不可计算：${sportLabel(nc.sport ?? '?')}${
              nc.reason ? `（${nc.reason}）` : ''
            }</span>`,
          )
        }
        // 需求 6.3：跨运动类型可比性未验证的类型逐日披露（分值照常计入）
        for (const [sport, status] of Object.entries(day?.unverified_sports ?? {})) {
          lines.push(
            `<span style="color:#92400e">${sportLabel(sport)}：${
              VERIFY_LABELS[status] ?? status
            }</span>`,
          )
        }
        if (day?.acwr_note) lines.push(`<span style="color:#92400e">${day.acwr_note}</span>`)
        return lines.join('<br/>')
      },
    },
    legend: {
      top: 0,
      left: 'center',
      itemWidth: 10,
      itemHeight: 10,
      textStyle: { fontSize: 11, color: '#6b7684' },
    },
    grid: { left: 46, right: 58, top: 40, bottom: 44 },
    xAxis: {
      type: 'category',
      data: dates,
      axisLine: { lineStyle: { color: '#e3e7ec' } },
      axisTick: { show: false },
      axisLabel: { fontSize: 10, rotate: 30, color: '#6b7684' },
    },
    yAxis: [
      {
        type: 'value',
        name: '负荷',
        max: (v: { max: number }) => Math.max(10, Math.ceil(v.max * 1.15)),
        nameTextStyle: { fontSize: 10, color: '#6b7684' },
        scale: true,
        axisLabel: { fontSize: 10, color: '#6b7684' },
        splitLine: { lineStyle: { color: '#eef1f5' } },
      },
      {
        type: 'value',
        name: 'ACWR',
        min: 0,
        max: 2.2,
        nameTextStyle: { fontSize: 10, color: '#6b7684' },
        axisLabel: { fontSize: 10, color: '#6b7684' },
        splitLine: { show: false },
      },
    ],
    series: acwrSeries,
  }

  const latest = days.length > 0 ? days[days.length - 1] : null
  const trainedDays = days.filter((d) => d.total > 0).length
  const weekly = useMemo(() => {
    if (days.length === 0) return 0
    return days.slice(-7).reduce((a, d) => a + d.total, 0)
  }, [days])
  const modalTotals = useMemo(() => {
    let hrss = 0
    let iwvl = 0
    const efs: number[] = []
    for (const d of days) {
      if (d.hrss_load != null) hrss += d.hrss_load
      if (d.iwvl_load != null) iwvl += stdIwvl(d.iwvl_load)
      if (d.aerobic_efficiency != null) efs.push(d.aerobic_efficiency)
    }
    return {
      hrss,
      iwvl,
      avgEf: efs.length > 0 ? efs.reduce((s, v) => s + v, 0) / efs.length : null,
      efCount: efs.length,
    }
  }, [days])

  const hr = series.data?.hr_params

  return (
    <section id="load" className="space-y-[var(--hs-gap)] pt-2">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[var(--hs-fs-h1)] font-bold" style={{ color: 'var(--hs-ink)' }}>
            训练负荷与 ACWR
          </h2>
          <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            左轴 = 负荷标准分 / CTL(42d) / ATL(7d) / TSB · 右轴 = EWMA ACWR（τ=7/42）
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="hs-label" htmlFor="load-from">
            从
          </label>
          <input
            id="load-from"
            type="date"
            value={from}
            onChange={(e) => setFrom(e.target.value)}
            className="hs-input"
          />
          <label className="hs-label" htmlFor="load-to">
            到
          </label>
          <input
            id="load-to"
            type="date"
            value={to}
            onChange={(e) => setTo(e.target.value)}
            className="hs-input"
          />
          <div className="flex gap-1">
            {[
              { label: '近 7 天', days: 6 },
              { label: '近 42 天', days: 41 },
              { label: '近 90 天', days: 89 },
            ].map((r) => {
              const today = todayISO()
              const active = to === today && from === addDays(today, -r.days)
              return (
                <button
                  key={r.days}
                  className={`hs-btn ${active ? 'hs-btn-active' : ''}`}
                  onClick={() => {
                    setFrom(addDays(today, -r.days))
                    setTo(today)
                  }}
                >
                  {r.label}
                </button>
              )
            })}
          </div>
        </div>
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
            <Metric
              label="单轨 ACWR (7/42)"
              value={latest.acwr == null ? '—' : latest.acwr.toFixed(2)}
              unit={
                latest.acwr == null
                  ? '不可计算'
                  : latest.acwr_uncertain
                    ? `${stateLabel(latest.acwr_state)} · 样本不足(<14d)`
                    : stateLabel(latest.acwr_state)
              }
              size="md"
            />
            <Metric
              label="体能 CTL / ATL / TSB"
              value={`${(latest.ctl_42d ?? 0).toFixed(1)} / ${(latest.atl_7d ?? 0).toFixed(1)}`}
              unit={`TSB ${(latest.tsb_42d ?? 0) >= 0 ? '+' : ''}${(latest.tsb_42d ?? 0).toFixed(1)}`}
              size="md"
            />
            <Metric label="今日 / 近 7 天负荷" value={`${latest.total.toFixed(1)} / ${weekly.toFixed(0)}`} unit="分" size="md" />
            <Metric
              label="区间 HRSS / 力量标准分"
              value={`${modalTotals.hrss.toFixed(0)} / ${modalTotals.iwvl.toFixed(0)}`}
              unit="有氧 / 力量(IWVL)"
              size="md"
            />
            <Metric
              label="有氧效率 EF 均值"
              value={modalTotals.avgEf == null ? '—' : modalTotals.avgEf.toFixed(3)}
              unit={modalTotals.efCount > 0 ? `${modalTotals.efCount} 次跑` : '无样本'}
              size="md"
            />
            <Metric
              label="Foster 单一性 / 压力"
              value={latest.monotony_7d == null ? '—' : latest.monotony_7d.toFixed(2)}
              unit={
                latest.weekly_strain == null
                  ? `${trainedDays}/${days.length} 天`
                  : `Strain ${latest.weekly_strain.toFixed(0)}`
              }
              size="md"
            />
          </div>
          {latest.monotony_7d != null && latest.monotony_7d >= 2.0 && (
            <div
              className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-micro)]"
              style={{
                borderColor: 'var(--hs-p2)',
                background: 'var(--hs-p2-soft)',
                color: 'var(--hs-p2)',
              }}
            >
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
            <button
              type="button"
              className={`hs-btn ${barMode === 'by_sport' ? 'hs-btn-active' : 'border-transparent bg-transparent'}`}
              onClick={() => setBarMode('by_sport')}
            >
              按运动类型
            </button>
            <button
              type="button"
              className={`hs-btn ${barMode === 'cross_modal' ? 'hs-btn-active' : 'border-transparent bg-transparent'}`}
              onClick={() => setBarMode('cross_modal')}
            >
              HRSS vs IWVL
            </button>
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
          无训练日照常计 0（EWMA 按 0 参与）；慢性 EWMA 为 0 时 ACWR 断线不补值。悬停可查看当日分类型负荷与不可计算原因。
        </p>
      </Section>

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
            负荷模型 v2.0.0：有氧 HRSS（个体 60min@LTHR=100 标尺，逐秒 TRIMP） / 力量 IWVL（Foster sRPE 锚定 R=22,556.8，先标准化再汇总）；单轨 42d CTL / 7d ATL / TSB 与 Foster 单一性监控。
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
