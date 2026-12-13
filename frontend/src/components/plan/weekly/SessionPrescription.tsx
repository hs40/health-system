/** 完整训练处方：热身 / 主项 / 放松 / 力量组（卡片下方跨列展开）。 */
import { formatPrescriptionStep, targetTypeLabel, type FullSession } from './format'

const labelStyle = { color: 'var(--hs-accent-ink)' }

export function SessionPrescription({ s }: { s: FullSession }) {
  const isStrength = s.sport === 'strength'
  const hasStrengthSets = Boolean(isStrength && s.strength?.length)
  const blocks: [string, Record<string, unknown>[]][] = [
    ['热身', s.warmup ?? []],
    ['主项', hasStrengthSets ? [] : (s.main ?? [])],
    ['放松', s.cooldown ?? []],
  ].filter(([, steps]) => steps.length > 0) as [string, Record<string, unknown>[]][]

  const rests = (s.strength ?? []).map((st) => st.rest_sec).filter((x) => typeof x === 'number' && x > 0)
  const restRangeText =
    rests.length === 0
      ? '60–150s'
      : Math.min(...rests) === Math.max(...rests)
        ? `${Math.min(...rests)}s`
        : `${Math.min(...rests)}–${Math.max(...rests)}s`

  const tLabel = targetTypeLabel(s.target_type)
  const metaParts = [
    !isStrength && tLabel !== '未指定' ? `目标 ${tLabel}` : '',
    !isStrength && s.target_hr_zone ? `强度 ${s.target_hr_zone}` : '',
    s.duration_min ? `总时长 ${s.duration_min} min` : '',
    s.distance_m ? `距离 ${s.distance_m} m` : '',
  ].filter(Boolean)

  return (
    <div className="space-y-2.5">
      {blocks.length > 0 && (
        <div className="grid gap-2.5 sm:grid-cols-3">
          {blocks.map(([label, steps]) => (
            <div key={label}>
              <div className="hs-label" style={labelStyle}>{label}</div>
              <ul className="mt-0.5 space-y-0.5">
                {steps.map((st, i) => (
                  <li key={i} style={{ color: 'var(--hs-ink-2)' }}>{formatPrescriptionStep(st)}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}

      {s.strength && s.strength.length > 0 && (
        <div>
          <div className="hs-label" style={labelStyle}>力量动作组</div>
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

      {isStrength && (
        <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>
          防失眠护栏：工作日建议 19:30 前完课，本课组间休息 {restRangeText}；禁止连续两天力量或高强度跑次日力量。
        </p>
      )}
      {s.rationale && (
        <p className="leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
          <span className="font-bold">依据：</span>{s.rationale}
        </p>
      )}
      {metaParts.length > 0 && (
        <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>{metaParts.join(' · ')}</div>
      )}
    </div>
  )
}
