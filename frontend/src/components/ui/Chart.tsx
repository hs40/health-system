/** ECharts 统一封装与 option 工厂：主题化配色 + 公共坐标轴/图例配置 + 点击数据点回调。 */
import { useMemo } from 'react'
import ReactEChartsCore from 'echarts-for-react/lib/core'
import type { EChartsOption } from 'echarts'
import { echarts } from './echarts'

export const CHART_COLORS = {
  ink: '#111827',
  ink3: '#6b7280',
  grid: '#e2e8f0',
  accent: '#ff5a1f',
  accentSoft: 'rgba(255,90,31,0.14)',
  p1: '#dc2626',
  p2: '#ea580c',
  p3: '#0284c7',
  p4: '#16a34a',
  run: '#ff5a1f',
  indoor: '#10b981',
  strength: '#7c3aed',
  sleep: '#2563eb',
}

/** 把 #rgb / #rrggbb 转成带透明度的 rgba */
export function withAlpha(hex: string, a: number): string {
  const h = hex.replace('#', '')
  const full = h.length === 3 ? h.split('').map((c) => c + c).join('') : h
  const n = Number.parseInt(full, 16)
  return Number.isFinite(n) ? `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})` : `rgba(31,94,255,${a})`
}

const BASE: EChartsOption = {
  textStyle: {
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif",
    color: CHART_COLORS.ink3,
  },
  grid: { left: 8, right: 12, top: 28, bottom: 8, containLabel: true },
}

export function categoryXAxis(data: (string | number)[], extra?: Record<string, unknown>) {
  return {
    type: 'category' as const,
    data,
    axisLine: { lineStyle: { color: CHART_COLORS.grid } },
    axisLabel: { fontSize: 10, color: CHART_COLORS.ink3 },
    axisTick: { show: false },
    ...extra,
  }
}

export function valueYAxis(name?: string, extra?: Record<string, unknown>) {
  return {
    type: 'value' as const,
    ...(name ? { name } : {}),
    nameTextStyle: { fontSize: 10, color: CHART_COLORS.ink3 },
    splitLine: { lineStyle: { color: CHART_COLORS.grid } },
    axisLabel: { fontSize: 10, color: CHART_COLORS.ink3 },
    ...extra,
  }
}

export function topLegend(extra?: Record<string, unknown>) {
  return {
    top: 0,
    left: 'center',
    itemWidth: 10,
    itemHeight: 10,
    textStyle: { fontSize: 11, color: CHART_COLORS.ink3 },
    ...extra,
  }
}

/** 构造带默认 tooltip / grid 的 EChartsOption，减少各图表重复样板。 */
export function baseChartOption(option: EChartsOption): EChartsOption {
  return {
    tooltip: { trigger: 'axis' },
    ...option,
    grid: { ...BASE.grid, ...(option.grid ?? {}) },
  }
}

export interface ChartPoint {
  date: string
  series: string
  value: number
}

export function Chart({
  option,
  height,
  onPointClick,
  empty,
  emptyText = '暂无数据',
}: {
  option: EChartsOption
  height?: number
  onPointClick?: (p: ChartPoint) => void
  empty?: boolean
  emptyText?: string
}) {
  const merged = useMemo<EChartsOption>(
    () => ({
      ...BASE,
      ...option,
      textStyle: { ...BASE.textStyle, ...(option.textStyle ?? {}) },
      grid: { ...BASE.grid, ...(option.grid ?? {}) },
    }),
    [option],
  )

  if (empty) {
    return (
      <div
        className="flex items-center justify-center rounded-[var(--hs-r-sm)] border border-dashed px-4 text-center text-[var(--hs-fs-small)] leading-relaxed"
        style={{
          height: height ?? 200,
          borderColor: 'var(--hs-border)',
          color: 'var(--hs-ink-4)',
          background: 'var(--hs-surface-2)',
        }}
      >
        {emptyText}
      </div>
    )
  }

  return (
    <ReactEChartsCore
      echarts={echarts}
      option={merged}
      style={{ height: height ?? 200, width: '100%' }}
      opts={{ renderer: 'canvas' }}
      notMerge
      lazyUpdate
      onEvents={
        onPointClick
          ? {
              click: (params: { componentType?: string; seriesName?: string; name?: string; value?: unknown }) => {
                if (params.componentType !== 'series') return
                const raw = Array.isArray(params.value) ? params.value[params.value.length - 1] : params.value
                const v = typeof raw === 'number' ? raw : Number(raw)
                if (Number.isFinite(v)) {
                  onPointClick({ date: String(params.name ?? ''), series: String(params.seriesName ?? ''), value: v })
                }
              },
            }
          : undefined
      }
    />
  )
}
