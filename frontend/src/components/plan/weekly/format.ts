/** 周计划卡片、处方与调课卡共用的类型与文案格式化。 */
import type { TrainingSession } from '../../../api/types'

export type FullSession = TrainingSession

export const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  evaluated: '已评估',
  confirmed: '已确认',
}

export const durationText = (s?: TrainingSession | null) => (s?.duration_min ? `${s.duration_min} min` : '—')

export const ZONE_LABELS: Record<string, string> = {
  Z1: '热身恢复',
  Z2: '轻松有氧',
  Z3: '有氧节奏',
  Z4: '阈值强度',
  Z5: '极限强度',
}

export function zoneLabel(z?: string | number | null): string {
  if (z == null || z === '') return ''
  const key = typeof z === 'number' ? `Z${z}` : String(z).toUpperCase()
  return ZONE_LABELS[key] ?? key
}

export function goalText(s: TrainingSession): string {
  if (s.sport === 'strength') return '力量与肌耐力（按组次）'
  if (s.sport === 'mobility') return '柔韧度与关节活动'
  if (!s.target_hr_zone) return '按处方执行'
  return ZONE_LABELS[s.target_hr_zone.toUpperCase()] ?? `${s.target_hr_zone} 区间有氧`
}

const TARGET_TYPE_LABEL: Record<string, string> = { pace: '配速', heartRate: '心率', open: '未指定' }
export const targetTypeLabel = (t?: string | null) => (!t ? '未指定' : (TARGET_TYPE_LABEL[t] ?? t))

/** 格式化单步或重复组训练处方步骤（周计划处方与今日调课卡共用）。 */
export function formatPrescriptionStep(st: Record<string, unknown>, zoneAsName = false): string {
  if (st['repeat'] && Array.isArray(st['steps'])) {
    const inner = (st['steps'] as Record<string, unknown>[]).map((x) => formatPrescriptionStep(x, zoneAsName)).join(' / ')
    return `重复 ${st['repeat']} 组：${inner}`
  }
  const parts: string[] = []
  const nameStr = String(st['name'] ?? '')
  if (st['name']) parts.push(nameStr)
  if (st['duration_sec']) {
    const sec = Number(st['duration_sec'])
    parts.push(sec < 90 ? `${Math.round(sec)}s` : `${Math.round(sec / 60)} min`)
  }
  if (st['distance_m']) parts.push(`${st['distance_m']} m`)
  if (st['pct_mas']) {
    parts.push(`${Math.round(Number(st['pct_mas']))}% MAS · 无心率强控`)
  } else if (st['hr_low'] && st['hr_high'] && (zoneAsName || !nameStr.includes('bpm'))) {
    parts.push(`${st['hr_low']}–${st['hr_high']} bpm`)
  } else if (st['hr_zone'] && (zoneAsName || !nameStr.includes(`Z${st['hr_zone']}`))) {
    parts.push(zoneAsName ? zoneLabel(st['hr_zone'] as number) : `Z${st['hr_zone']}`)
  }
  return parts.join(' · ') || '—'
}
