/** ECharts 统一封装：主题化配色 + 点击数据点回调（需求：交互查看数据点）。 */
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

const BASE: EChartsOption = {
  textStyle: {
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif",
    color: CHART_COLORS.ink3,
  },
  grid: { left: 8, right: 12, top: 28, bottom: 8, containLabel: true },
}

export interface ChartPoint {
  /** x 轴类目（日期） */
  date: string
  /** 系列名 */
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
                const raw = Array.isArray(params.value)
                  ? params.value[params.value.length - 1]
                  : params.value
                const v = typeof raw === 'number' ? raw : Number(raw)
                if (!Number.isFinite(v)) return
                onPointClick({ date: String(params.name ?? ''), series: String(params.seriesName ?? ''), value: v })
              },
            }
          : undefined
      }
    />
  )
}
