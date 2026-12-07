/**
 * 运动类型中文名与图表配色。
 *
 * 系统里存在两套运动类型写法，映射表必须同时覆盖：
 *   1. **活动/负荷数据**：后端 Sport 枚举值，snake_case
 *      （running / indoor_cardio / strength_training）
 *   2. **训练计划会话**：LLM 生成的周计划/处方使用 camelCase
 *      （running / indoorCardio / strength）
 * 只覆盖其中一套会导致页面直接展示原始枚举名（"STRENGTH_TRAINING"/"strength"）。
 */

/** 运动类型中文名（未列出的按原样展示，不静默吞掉未知类型）。 */
export const SPORT_LABELS: Record<string, string> = {
  running: '跑步',
  indoor_cardio: '室内有氧',
  indoorCardio: '室内有氧',
  strength_training: '力量',
  strength: '力量',
  mobility: '柔韧拉伸',
  yoga: '柔韧拉伸',
  lap_swimming: '游泳',
  lapSwimming: '游泳',
  hiit: 'HIIT',
  hiking: '徒步',
  walking: '步行',
  meditation: '冥想',
  breathwork: '呼吸训练',
  other: '其他',
}

/**
 * 图表系列配色：**多巴胺活力运动撞色「霓虹赛道」（方案 B）**。
 *
 * 每种运动类型拥有独立鲜明的多巴胺身份色，跨月历、负荷图、周报、月报全站统一。
 */
export const SPORT_COLORS: Record<string, string> = {
  running: '#FF5A1F',
  strength_training: '#7C3AED',
  strength: '#7C3AED',
  indoor_cardio: '#10B981',
  indoorCardio: '#10B981',
  mobility: '#EAB308',
  yoga: '#EAB308',
  lap_swimming: '#06B6D4',
  lapSwimming: '#06B6D4',
  hiit: '#F43F5E',
  hiking: '#65A30D',
  walking: '#3B82F6',
  meditation: '#A855F7',
  breathwork: '#0284C7',
  other: '#94A3B8',
}

export function sportLabel(sport: string): string {
  return SPORT_LABELS[sport] ?? sport
}

export function sportColor(sport: string): string {
  return SPORT_COLORS[sport] ?? '#94A3B8'
}

/**
 * 图例与堆叠顺序：跑步（最底、最深）→ 力量 → 室内有氧 → 其他。
 * 顺序固定后，颜色的深浅含义才稳定，不随当日出现的类型变化。
 */
const SPORT_RANK: Record<string, number> = {
  running: 0,
  strength_training: 1,
  strength: 1,
  indoor_cardio: 2,
  indoorCardio: 2,
}

export function sportRank(sport: string): number {
  return SPORT_RANK[sport] ?? 9
}
