/** 报告页公共纯数据层：类型、常量、索引与格式化（React hooks 见 hooks/reportQueries.ts）。 */
import type { DailyReport, MonthlyReport, PlanConflict, WeeklyReport } from '../api/types'

export type { PlanConflict }

export interface GoalItem {
  label: string; unit: string; direction: 'up' | 'down'; hint: string
  value: number | null; baseline: number | null; delta: number | null
  source: 'measured' | 'derived' | 'insufficient'
  baseline_start: string; baseline_end: string; range_start: string; range_end: string
  limitations: string[]; weight?: number; season?: string; metric?: string
}

export type GoalKey = 'cardio' | 'fatLossMuscle' | 'flexibility' | 'muscleEndurance' | 'maxStrength'
export type GoalProgress = Partial<Record<GoalKey | 'fatLoss', GoalItem>>

export const GOAL_ORDER: GoalKey[] = ['cardio', 'fatLossMuscle', 'flexibility', 'muscleEndurance', 'maxStrength']
export const GOAL_NAMES: Record<GoalKey, string> = {
  cardio: '心肺功能', fatLossMuscle: '减脂增肌', flexibility: '柔韧度', muscleEndurance: '肌肉耐力', maxStrength: '最大力量',
}
export const CONFLICT_KIND_LABEL: Record<string, string> = {
  recovery_gap: '恢复间隔', night_shift: '夜班影响', load_spike: '负荷尖峰', sport_conflict: '类型冲突',
  goal_mismatch: '目标偏差', long_run_share: '长跑占比', polarization_cap: '80/20极化', hiee_freq_cap: '高强超限', weekly_progression_cap: '跑量增幅',
}

export interface IndexItem { key: string; date: string; week_end?: string; version: number }
export const markedSet = (items: IndexItem[] | undefined) => new Set((items ?? []).map((i) => i.key))

export function goalsOf(report: DailyReport | WeeklyReport | MonthlyReport | undefined): GoalProgress | null {
  const g = ((report as { goal_progress?: unknown } | undefined)?.goal_progress as Record<string, unknown> | undefined)?.['goals']
  return g && typeof g === 'object' ? (g as GoalProgress) : null
}

export function num(v: unknown, digits = 1, fallback = '—'): string | number {
  if (v === null || v === undefined || v === '') return fallback
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? (Number.isInteger(n) ? n : Number(n.toFixed(digits))) : fallback
}

export const numOrNull = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null)
export const txt = (v: unknown, fallback = '—'): string => (v === null || v === undefined || v === '' ? fallback : String(v))

const pad2 = (n: number) => String(n).padStart(2, '0')

export function weeklyGenState(weekStart: string, now = new Date()): { due: boolean; text: string } {
  const end = new Date(`${weekStart}T00:00:00`)
  end.setDate(end.getDate() + 7)
  end.setHours(8, 0, 0, 0)
  return { due: now >= end, text: `${end.getMonth() + 1}/${pad2(end.getDate())} 周一 08:00` }
}

export function monthlyGenState(month: string, now = new Date()): { due: boolean; text: string } {
  const [y, m] = month.split('-').map(Number)
  const dueDate = new Date(y, m, 1, 8, 0, 0)
  return { due: now >= dueDate, text: `${dueDate.getFullYear()}/${pad2(dueDate.getMonth() + 1)}/01 08:00` }
}
