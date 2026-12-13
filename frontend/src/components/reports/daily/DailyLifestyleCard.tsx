/** 日报「生活日志与夜间风险」展示卡。 */
import type { DailyReport } from '../../../api/types'
import { Chip, type Tone } from '../../ui/badges'
import { Section } from '../../ui/layout'
import { GentleAlertList } from '../shared'

export function DailyLifestyleCard({ report }: { report: DailyReport }) {
  const ls = (report.lifestyle ?? null) as Record<string, unknown> | null
  if (!ls) return null

  const alcoholPrev = Boolean(ls['alcohol_prev'])
  const alcoholLabel = typeof ls['alcohol_prev_label'] === 'string' ? ls['alcohol_prev_label'] : null
  const alcoholNote = typeof ls['alcohol_day_plus_1_note'] === 'string' ? ls['alcohol_day_plus_1_note'] : null

  const ww = (ls['weight_weekly'] ?? null) as Record<string, unknown> | null
  const wDelta = ww && typeof ww['delta_kg'] === 'number' ? (ww['delta_kg'] as number) : null
  const wCur = ww && typeof ww['cur_mean_kg'] === 'number' ? (ww['cur_mean_kg'] as number) : null
  const wTier = ww && typeof ww['tier'] === 'string' ? ww['tier'] : 'none'
  const weightWarn = wTier.includes('warn')

  const [nightPrev, nightToday] = [Boolean(ls['night_shift_prev']), Boolean(ls['night_shift_today'])]
  const nightLabel = nightPrev && nightToday
    ? '昨夜下夜班 · 今日夜班'
    : nightPrev ? '下夜班次日（防高强度）' : nightToday ? '今日夜班（<=45min · 16:00 补觉）' : '无夜班'

  const spo2Lowest = typeof ls['spo2_lowest'] === 'number' ? (ls['spo2_lowest'] as number) : null
  const spo2Below80 = Boolean(ls['spo2_below_80'])
  const alerts = Array.isArray(ls['gentle_alerts']) ? (ls['gentle_alerts'] as Array<{ code?: string; level?: string; title?: string; message?: string }>) : []

  const cards: { label: string; value: string; warn?: boolean; accent?: boolean; chip?: [Tone, string]; tabular?: boolean }[] = [
    { label: '前晚饮酒（Day+1）', value: alcoholPrev ? `${alcoholLabel || '已饮酒'} · 禁升档` : '未饮酒', warn: alcoholPrev },
    {
      label: '近 7 日均体重波动',
      value: wDelta != null ? `${wDelta >= 0 ? '+' : ''}${wDelta.toFixed(2)} kg` : wCur != null ? `${wCur.toFixed(1)} kg` : '—',
      warn: weightWarn,
      tabular: true,
      chip: wTier !== 'none' ? [weightWarn ? 'p2' : 'neutral', weightWarn ? '关注' : '轻波动'] : undefined,
    },
    { label: '夜班状态', value: nightLabel, accent: nightPrev || nightToday },
    { label: '夜间最低血氧', value: spo2Lowest != null ? `${spo2Lowest}%` : '—', warn: spo2Below80, tabular: true, chip: spo2Below80 ? ['p2', '跌破 80%'] : undefined },
  ]

  return (
    <Section id="sec-lifestyle" title="生活日志与夜间风险" hint="同步 Garmin 饮酒（Day+1）、7 日均值体重波动、夜班轮班与夜间最低血氧">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {cards.map((c) => (
          <div
            key={c.label}
            className="rounded-[var(--hs-r-sm)] border p-2.5"
            style={{
              borderColor: c.warn ? 'var(--hs-p2)' : c.accent ? 'var(--hs-accent)' : 'var(--hs-border)',
              background: c.warn ? 'var(--hs-p2-soft)' : c.accent ? 'var(--hs-accent-soft)' : 'var(--hs-surface-2)',
            }}
          >
            <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>{c.label}</div>
            <div className="mt-0.5 flex items-center gap-1.5">
              <span className={`text-[var(--hs-fs-small)] font-semibold ${c.tabular ? 'tabular-nums' : ''}`} style={{ color: c.warn ? 'var(--hs-p2)' : 'var(--hs-ink)' }}>
                {c.value}
              </span>
              {c.chip && <Chip tone={c.chip[0]}>{c.chip[1]}</Chip>}
            </div>
          </div>
        ))}
      </div>
      {alcoholNote && <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-p2)' }}>{alcoholNote}</p>}
      <GentleAlertList alerts={alerts} />
    </Section>
  )
}
