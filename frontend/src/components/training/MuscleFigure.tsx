/** Garmin 人体肌肉图（正/背面并排，全部走设计 token 配色）。 */
import { useMemo } from 'react'
import type { MuscleRegion } from '../../api/training'

type RectTuple = readonly [number, number, number, number]

/** [front[], back[]] 矩形列表（viewBox 0 0 180 400） */
const SHAPES: Record<string, readonly [readonly RectTuple[], readonly RectTuple[]]> = {
  SHOULDERS: [[[40, 70, 26, 20], [114, 70, 26, 20]], [[40, 70, 26, 20], [114, 70, 26, 20]]],
  CHEST: [[[66, 92, 48, 28]], []],
  BICEPS: [[[32, 98, 16, 32], [132, 98, 16, 32]], []],
  TRICEPS: [[], [[32, 98, 16, 32], [132, 98, 16, 32]]],
  FOREARM: [[[30, 138, 14, 44], [136, 138, 14, 44]], [[30, 138, 14, 44], [136, 138, 14, 44]]],
  ABS: [[[78, 132, 24, 52]], []],
  OBLIQUES: [[[62, 138, 14, 44], [104, 138, 14, 44]], []],
  HIPS: [[[76, 188, 28, 20]], []],
  QUADS: [[[66, 222, 22, 68], [92, 222, 22, 68]], []],
  ABDUCTORS: [[], [[60, 202, 16, 30], [104, 202, 16, 30]]],
  ADDUCTORS: [[[82, 224, 7, 58], [91, 224, 7, 58]], []],
  HAMSTRINGS: [[], [[66, 222, 22, 68], [92, 222, 22, 68]]],
  CALVES: [[[68, 302, 20, 50], [92, 302, 20, 50]], [[68, 302, 20, 50], [92, 302, 20, 50]]],
  TRAPS: [[], [[70, 66, 40, 24]]],
  LATS: [[], [[58, 94, 26, 46], [96, 94, 26, 46]]],
  LOWER_BACK: [[], [[76, 144, 28, 40]]],
  GLUTES: [[], [[64, 190, 24, 30], [92, 190, 24, 30]]],
}

const BODY_OUTLINE = (
  <g fill="var(--hs-surface-2)" stroke="var(--hs-border-strong)" strokeWidth={1.2}>
    <ellipse cx={90} cy={30} rx={17} ry={21} />
    <rect x={83} y={49} width={14} height={13} rx={3} />
    <path d="M52 66 L128 66 L116 210 L64 210 Z" />
    <path d="M52 66 L36 70 L26 194 L42 198 L58 92 Z" />
    <path d="M128 66 L144 70 L154 194 L138 198 L122 92 Z" />
    <path d="M64 210 L88 210 L84 382 L66 382 Z" />
    <path d="M92 210 L116 210 L114 382 L96 382 Z" />
  </g>
)

const fillOf = (level: MuscleRegion['level']) =>
  level === 'primary' ? 'var(--hs-accent)' : level === 'secondary' ? 'var(--hs-accent-soft)' : 'var(--hs-border)'

function BodyView({ side, regions }: { side: 'front' | 'back'; regions: Map<string, MuscleRegion> }) {
  const idx = side === 'front' ? 0 : 1
  return (
    <svg viewBox="0 0 180 400" className="w-full" style={{ maxWidth: 168 }} role="img" aria-label={`人体肌肉图（${side === 'front' ? '正面' : '背面'}）`}>
      {BODY_OUTLINE}
      {Object.entries(SHAPES).map(([code, sides]) => {
        const region = regions.get(code)
        const shapes = sides[idx]
        if (!region || shapes.length === 0) return null
        return (
          <g key={code}>
            {shapes.map(([x, y, w, h], i) => (
              <rect
                key={i}
                x={x}
                y={y}
                width={w}
                height={h}
                rx={6}
                fill={fillOf(region.level)}
                stroke={region.level === 'secondary' ? 'var(--hs-accent)' : 'none'}
                strokeWidth={1}
              >
                <title>{`${region.zh}（${region.en}）· ${region.level === 'primary' ? '主要' : region.level === 'secondary' ? '次要' : '未涉及'}`}</title>
              </rect>
            ))}
          </g>
        )
      })}
    </svg>
  )
}

export function MuscleFigure({ regions }: { regions: MuscleRegion[] }) {
  const regionMap = useMemo(() => new Map(regions.map((r) => [r.code, r])), [regions])
  const involved = regions.filter((r) => r.level !== 'none')
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap justify-center gap-8">
        {(['front', 'back'] as const).map((side) => (
          <div key={side} className="flex flex-col items-center gap-1">
            <span className="hs-label">{side === 'front' ? '正面' : '背面'}</span>
            <BodyView side={side} regions={regionMap} />
          </div>
        ))}
      </div>
      {involved.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {involved.map((r) => (
            <span
              key={r.code}
              title={r.en}
              className="inline-flex items-baseline gap-1 rounded-[var(--hs-r-sm)] border px-2.5 py-1 text-[var(--hs-fs-small)] font-semibold"
              style={{
                borderColor: r.level === 'primary' ? 'var(--hs-accent)' : 'var(--hs-border-strong)',
                background: r.level === 'primary' ? 'var(--hs-accent)' : 'var(--hs-accent-soft)',
                color: r.level === 'primary' ? '#fff' : 'var(--hs-accent-ink)',
              }}
            >
              {r.zh}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
