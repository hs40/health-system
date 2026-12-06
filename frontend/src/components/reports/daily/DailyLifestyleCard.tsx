/**
 * 日报「生活日志与夜间风险」展示卡：
 * - 显式展示前晚饮酒（Day+1 恢复约束）、本周体重均值波动、夜班状态、夜间最低血氧；
 * - 渲染非阻断性四档体重警示与夜间最低血氧跌破 80% 警示。
 */
import type { DailyReport } from '../../../api/types'
import { Chip } from '../../ui/badges'
import { Section } from '../../ui/layout'

interface LifestyleAlert {
  code?: string
  level?: string
  title?: string
  message?: string
}

export function DailyLifestyleCard({ report }: { report: DailyReport }) {
  const ls = (report.lifestyle ?? null) as Record<string, unknown> | null
  if (!ls) return null

  const alcoholPrev = Boolean(ls['alcohol_prev'])
  const alcoholLabel = typeof ls['alcohol_prev_label'] === 'string' ? ls['alcohol_prev_label'] : null
  const alcoholNote = typeof ls['alcohol_day_plus_1_note'] === 'string' ? ls['alcohol_day_plus_1_note'] : null

  const weightWeekly = (ls['weight_weekly'] ?? null) as Record<string, unknown> | null
  const wDelta =
    weightWeekly && typeof weightWeekly['delta_kg'] === 'number'
      ? (weightWeekly['delta_kg'] as number)
      : null
  const wCur =
    weightWeekly && typeof weightWeekly['cur_mean_kg'] === 'number'
      ? (weightWeekly['cur_mean_kg'] as number)
      : null
  const wTier = weightWeekly && typeof weightWeekly['tier'] === 'string' ? weightWeekly['tier'] : 'none'

  const nightPrev = Boolean(ls['night_shift_prev'])
  const nightToday = Boolean(ls['night_shift_today'])

  const spo2Lowest = typeof ls['spo2_lowest'] === 'number' ? (ls['spo2_lowest'] as number) : null
  const spo2Below80 = Boolean(ls['spo2_below_80'])

  const alerts = Array.isArray(ls['gentle_alerts'])
    ? (ls['gentle_alerts'] as LifestyleAlert[])
    : []

  const nightLabel =
    nightPrev && nightToday
      ? '昨夜下夜班 · 今日夜班'
      : nightPrev
        ? '下夜班次日（防高强度）'
        : nightToday
          ? '今日夜班（<=45min · 16:00 补觉）'
          : '无夜班'

  const weightWarn = wTier.includes('warn')
  const weightAlert = wTier !== 'none'

  return (
    <Section
      id="sec-lifestyle"
      title="生活日志与夜间风险"
      hint="同步 Garmin 饮酒（Day+1）、7 日均值体重波动、夜班轮班与夜间最低血氧"
    >
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5"
          style={{
            borderColor: alcoholPrev ? 'var(--hs-p2)' : 'var(--hs-border)',
            background: alcoholPrev ? 'var(--hs-p2-soft)' : 'var(--hs-surface-2)',
          }}
        >
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            前晚饮酒（Day+1）
          </div>
          <div
            className="mt-0.5 text-[var(--hs-fs-small)] font-semibold"
            style={{ color: alcoholPrev ? 'var(--hs-p2)' : 'var(--hs-ink)' }}
          >
            {alcoholPrev ? `${alcoholLabel || '已饮酒'} · 禁升档` : '未饮酒'}
          </div>
        </div>

        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5"
          style={{
            borderColor: weightWarn ? 'var(--hs-p2)' : 'var(--hs-border)',
            background: weightWarn ? 'var(--hs-p2-soft)' : 'var(--hs-surface-2)',
          }}
        >
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            近 7 日均体重波动
          </div>
          <div className="mt-0.5 flex items-center gap-1.5">
            <span
              className="text-[var(--hs-fs-small)] font-semibold tabular-nums"
              style={{ color: weightWarn ? 'var(--hs-p2)' : 'var(--hs-ink)' }}
            >
              {wDelta != null ? `${wDelta >= 0 ? '+' : ''}${wDelta.toFixed(2)} kg` : wCur != null ? `${wCur.toFixed(1)} kg` : '—'}
            </span>
            {weightAlert && (
              <Chip tone={weightWarn ? 'p2' : 'neutral'}>
                {weightWarn ? '关注' : '轻波动'}
              </Chip>
            )}
          </div>
        </div>

        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5"
          style={{
            borderColor: nightPrev || nightToday ? 'var(--hs-accent)' : 'var(--hs-border)',
            background: nightPrev || nightToday ? 'var(--hs-accent-soft)' : 'var(--hs-surface-2)',
          }}
        >
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            夜班状态
          </div>
          <div className="mt-0.5 text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
            {nightLabel}
          </div>
        </div>

        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5"
          style={{
            borderColor: spo2Below80 ? 'var(--hs-p2)' : 'var(--hs-border)',
            background: spo2Below80 ? 'var(--hs-p2-soft)' : 'var(--hs-surface-2)',
          }}
        >
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            夜间最低血氧
          </div>
          <div className="mt-0.5 flex items-center gap-1.5">
            <span
              className="text-[var(--hs-fs-small)] font-semibold tabular-nums"
              style={{ color: spo2Below80 ? 'var(--hs-p2)' : 'var(--hs-ink)' }}
            >
              {spo2Lowest != null ? `${spo2Lowest}%` : '—'}
            </span>
            {spo2Below80 && <Chip tone="p2">跌破 80%</Chip>}
          </div>
        </div>
      </div>

      {alcoholNote && (
        <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-p2)' }}>
          {alcoholNote}
        </p>
      )}

      {alerts.map((a, idx) => {
        const isWarn = a.level === 'warn' || String(a.code || '').includes('warn')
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
              {a.title || '温和风险提示'}
            </div>
            <p className="mt-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
              {a.message}
            </p>
          </div>
        )
      })}
    </Section>
  )
}
