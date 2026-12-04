/** 完整训练处方：热身 / 主项 / 放松 / 力量组，直接铺开（卡片下方跨列展开）。 */
import { targetTypeLabel, type FullSession } from './format'

const labelStyle = { color: 'var(--hs-accent-ink)' }

function singleStepText(st: Record<string, unknown>): string {
  const parts: string[] = []
  if (st['name']) parts.push(String(st['name']))
  if (st['duration_sec']) parts.push(`${Math.round(Number(st['duration_sec']) / 60)} min`)
  if (st['distance_m']) parts.push(`${st['distance_m']} m`)
  const hrLow = st['hr_low']
  const hrHigh = st['hr_high']
  const nameStr = String(st['name'] ?? '')
  if (hrLow && hrHigh && !nameStr.includes('bpm')) {
    parts.push(`${hrLow}–${hrHigh} bpm`)
  } else if (st['hr_zone'] && !nameStr.includes(`Z${st['hr_zone']}`)) {
    parts.push(`Z${st['hr_zone']}`)
  }
  return parts.join(' · ') || '—'
}

function stepText(st: Record<string, unknown>): string {
  if (st['repeat'] && Array.isArray(st['steps'])) {
    const inner = (st['steps'] as Record<string, unknown>[]).map(singleStepText).join(' / ')
    return `重复 ${st['repeat']} 组：${inner}`
  }
  return singleStepText(st)
}

export function SessionPrescription({ s }: { s: FullSession }) {
  const hasStrengthSets = Boolean(s.sport === 'strength' && s.strength && s.strength.length > 0)
  const blocks: [string, Record<string, unknown>[]][] = [
    ['热身', s.warmup ?? []],
    ['主项', hasStrengthSets ? [] : (s.main ?? [])],
    ['放松', s.cooldown ?? []],
  ]
  const tLabel = targetTypeLabel(s.target_type)
  const metaParts = [
    tLabel && tLabel !== '未指定' ? `目标 ${tLabel}` : '',
    s.target_hr_zone ? `强度 ${s.target_hr_zone}` : '',
    s.duration_min ? `总时长 ${s.duration_min} min` : '',
    s.distance_m ? `距离 ${s.distance_m} m` : '',
  ].filter(Boolean)

  return (
    <div className="space-y-2.5">
      {blocks.some(([, steps]) => steps.length > 0) && (
        <div className="grid gap-2.5 sm:grid-cols-3">
          {blocks
            .filter(([, steps]) => steps.length > 0)
            .map(([label, steps]) => (
              <div key={label}>
                <div className="hs-label" style={labelStyle}>
                  {label}
                </div>
                <ul className="mt-0.5 space-y-0.5">
                  {steps.map((st, i) => (
                    <li key={i} style={{ color: 'var(--hs-ink-2)' }}>
                      {stepText(st)}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
        </div>
      )}

      {s.strength && s.strength.length > 0 && (
        <div>
          <div className="hs-label" style={labelStyle}>
            力量动作组
          </div>
          <ul className="mt-1 grid gap-x-4 gap-y-1 sm:grid-cols-2 lg:grid-cols-3">
            {s.strength.map((st, i) => (
              <li key={i} style={{ color: 'var(--hs-ink-2)' }}>
                {st.exercise} {st.sets}×{st.reps}
                {st.load_kg ? ` @${st.load_kg}kg` : '（负荷自选）'} 休息 {st.rest_sec}s
              </li>
            ))}
          </ul>
        </div>
      )}

      {s.sport === 'strength' && (
        <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>
          防失眠护栏：默认建议 19:30 前完成，组间休息 60–90s；禁止连续两天力量或高强度跑次日力量。
        </p>
      )}

      {s.rationale && (
        <p className="leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
          <span className="font-bold">依据：</span>
          {s.rationale}
        </p>
      )}
      {metaParts.length > 0 && (
        <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
          {metaParts.join(' · ')}
        </div>
      )}
    </div>
  )
}
