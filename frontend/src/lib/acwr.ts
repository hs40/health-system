/**
 * ACWR 参考区间（SSE v3.1.0 五档风控）与图表语义色。
 */

export interface AcwrZone {
  key: string
  /** 图内标签（含范围，便于脱离图例也能读懂） */
  label: string
  /** 图例/悬停用的短名 */
  short: string
  from: number
  to: number
  /** 背景填充（极淡） */
  fill: string
  /** 语义前景色（图例色块描边、短标签） */
  fg: string
  /** 最佳区：加描边并加重标签 */
  emphasize?: boolean
}

export const ACWR_ZONES: AcwrZone[] = [
  {
    key: 'undertraining',
    label: '训练不足 <0.80',
    short: '训练不足',
    from: 0,
    to: 0.8,
    fill: 'rgba(37,99,235,0.05)',
    fg: '#2563EB',
  },
  {
    key: 'sweet_spot',
    label: '最佳区 0.80–1.30',
    short: '最佳区',
    from: 0.8,
    to: 1.3,
    fill: 'rgba(22,163,74,0.11)',
    fg: '#16A34A',
    emphasize: true,
  },
  {
    key: 'caution',
    label: '注意区 1.31–1.49',
    short: '注意区',
    from: 1.3,
    to: 1.5,
    fill: 'rgba(234,179,8,0.08)',
    fg: '#CA8A04',
  },
  {
    key: 'yellow_flag',
    label: '黄旗预警 1.50–1.99',
    short: '黄旗预警',
    from: 1.5,
    to: 2.0,
    fill: 'rgba(234,88,12,0.08)',
    fg: '#EA580C',
  },
  {
    key: 'red_flag',
    label: '红旗拦截 ≥2.00',
    short: '红旗拦截',
    from: 2.0,
    to: 2.4,
    fill: 'rgba(220,38,38,0.09)',
    fg: '#DC2626',
  },
]

export function acwrZone(state?: string | null): AcwrZone | undefined {
  return ACWR_ZONES.find((z) => z.key === state)
}

/** 有氧/综合 ACWR 折线：炭黑粗线压场 */
export const ACWR_LINE_COLOR = '#111827'
/** 力量轨 ACWR 折线：紫罗兰虚线 */
export const STRENGTH_ACWR_LINE_COLOR = '#7C3AED'
