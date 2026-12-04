/**
 * 日报「生活日志与夜间风险」展示卡：
 * - 显式展示前晚饮酒（Day+1 暴跌观察）、艾司唑仑剂量（0.25 vs 0.5 mg）、夜班状态、夜间最低血氧；
 * - 命中「饮酒 + 0.5mg 艾司唑仑」叠加夜间最低血氧跌破 80% 风险时，弹出柔和温和警示。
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

  const estMg = typeof ls['estazolam_prev_mg'] === 'number' ? (ls['estazolam_prev_mg'] as number) : 0
  const estTier = typeof ls['estazolam_prev_tier'] === 'string' ? ls['estazolam_prev_tier'] : 'none'

  const nightPrev = Boolean(ls['night_shift_prev'])
  const nightToday = Boolean(ls['night_shift_today'])

  const spo2Lowest = typeof ls['spo2_lowest'] === 'number' ? (ls['spo2_lowest'] as number) : null
  const spo2Below80 = Boolean(ls['spo2_below_80'])
  const combo05 = Boolean(ls['alcohol_estazolam_05_combo'])

  const alerts = Array.isArray(ls['gentle_alerts'])
    ? (ls['gentle_alerts'] as LifestyleAlert[])
    : []

  const nightLabel =
    nightPrev && nightToday
      ? '昨夜下夜班 · 今日夜班'
      : nightPrev
        ? '下夜班次日（防高强度）'
        : nightToday
          ? '今日夜班（19:30 前完课）'
          : '无夜班'

  return (
    <Section
      id="sec-lifestyle"
      title="生活日志与夜间风险"
      hint="同步 Garmin 前晚习惯记录（饮酒 Day+1 / 艾司唑仑 0.25 vs 0.5mg / 夜班）与夜间最低血氧"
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
            {alcoholPrev ? `${alcoholLabel || '已饮酒'} · 暴跌窗口` : '未饮酒'}
          </div>
        </div>

        <div
          className="rounded-[var(--hs-r-sm)] border p-2.5"
          style={{
            borderColor: estMg >= 0.5 ? 'var(--hs-p2)' : 'var(--hs-border)',
            background: estMg >= 0.5 ? 'var(--hs-p2-soft)' : 'var(--hs-surface-2)',
          }}
        >
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            艾司唑仑剂量
          </div>
          <div className="mt-0.5 flex items-center gap-1.5">
            <span
              className="text-[var(--hs-fs-small)] font-semibold"
              style={{ color: estMg >= 0.5 ? 'var(--hs-p2)' : 'var(--hs-ink)' }}
            >
              {estMg > 0 ? estTier : '0 mg（未用药）'}
            </span>
            {estMg > 0 && (
              <Chip tone={estMg >= 0.5 ? 'p2' : 'neutral'}>
                {estMg >= 0.5 ? '0.5mg 加量' : '0.25mg 常规'}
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
        const isCombo = String(a.code || '').startsWith('alcohol_estazolam_05') || combo05
        return (
          <div
            key={a.code ?? idx}
            role="status"
            className="rounded-[var(--hs-r-sm)] border px-3 py-2.5 text-[var(--hs-fs-small)] leading-relaxed"
            style={{
              borderColor: isCombo ? '#e2a93b' : 'var(--hs-border)',
              background: isCombo ? 'rgba(245, 180, 65, 0.12)' : 'var(--hs-surface-2)',
              color: 'var(--hs-ink-2)',
            }}
          >
            <div className="font-semibold" style={{ color: isCombo ? '#9a6200' : 'var(--hs-ink)' }}>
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
