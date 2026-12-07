/**
 * 运动项目双色扁平 SVG 图标（方案 A：Duotone Sport SVG，0 新增依赖）。
 *
 * 覆盖全站 9 种登记运动 + 1 兜底类型（含 snake_case 与 camelCase 兼容），
 * 1.9px 圆角描边 + 20% 同色半透明填充，与多巴胺运动色板保持一致。
 */
import { sportColor } from '../../lib/sports'

function normalizeSport(sport: string): string {
  const s = String(sport || '').trim()
  switch (s) {
    case 'running':
      return 'running'
    case 'strength_training':
    case 'strength':
      return 'strength'
    case 'indoor_cardio':
    case 'indoorCardio':
      return 'indoor_cardio'
    case 'mobility':
    case 'yoga':
    case 'flexibility':
      return 'mobility'
    case 'lap_swimming':
    case 'lapSwimming':
      return 'lap_swimming'
    case 'hiit':
      return 'hiit'
    case 'hiking':
      return 'hiking'
    case 'walking':
      return 'walking'
    case 'meditation':
      return 'meditation'
    case 'breathwork':
      return 'breathwork'
    default:
      return 'other'
  }
}

export function SportIcon({
  sport,
  size = 15,
  color,
  className = '',
}: {
  sport: string
  size?: number
  color?: string
  className?: string
}) {
  const kind = normalizeSport(sport)
  const resolvedColor = color || sportColor(sport)

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.9}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`shrink-0 ${className}`}
      style={{ color: resolvedColor }}
      aria-hidden="true"
    >
      {kind === 'running' && (
        <>
          <circle cx="14.5" cy="5.5" r="2" fill="currentColor" fillOpacity={0.22} />
          <path d="M8 10.5l3.2-1.8 2.8 2.2-2.2 4.1 3.7 2.5V21" />
          <path d="M5 18.5l4.2-2.2 1.6-2.8" />
          <path d="M14.5 11h4" />
          <path d="M3.5 9h3M2.5 13h2.5" />
        </>
      )}
      {kind === 'strength' && (
        <>
          <rect x="4" y="8.5" width="3.2" height="7" rx="1" fill="currentColor" fillOpacity={0.22} />
          <rect x="16.8" y="8.5" width="3.2" height="7" rx="1" fill="currentColor" fillOpacity={0.22} />
          <rect x="2" y="10.2" width="2" height="3.6" rx="0.6" />
          <rect x="20" y="10.2" width="2" height="3.6" rx="0.6" />
          <path d="M7.2 12h9.6" />
        </>
      )}
      {kind === 'indoor_cardio' && (
        <>
          <circle cx="12" cy="12" r="8.5" fill="currentColor" fillOpacity={0.18} />
          <path d="M6.2 12h2.4l1.7-3.6 2.6 7.2 1.8-3.6h3" />
        </>
      )}
      {kind === 'mobility' && (
        <>
          <circle cx="12" cy="5.5" r="2" fill="currentColor" fillOpacity={0.22} />
          <path d="M4.8 11.5c2.6-1.8 4.9-2 7.2-2s4.6.2 7.2 2" />
          <path d="M12 9.5v5l-4.5 5M12 14.5l4.5 5" />
        </>
      )}
      {kind === 'lap_swimming' && (
        <>
          <circle cx="16.5" cy="7.5" r="1.9" fill="currentColor" fillOpacity={0.22} />
          <path d="M4 15.5c2-1.5 4-1.5 6 0s4 1.5 6 0 4-1.5 4 0" />
          <path d="M4 19c2-1.2 4-1.2 6 0s4 1.2 6 0 4-1.2 4 0" />
          <path d="M6.5 12l4-3 3.5 2.5" />
        </>
      )}
      {kind === 'hiit' && (
        <path
          d="M13 3L5.5 13.5h5.5L9.8 21 18.5 10.5H13V3z"
          fill="currentColor"
          fillOpacity={0.22}
        />
      )}
      {kind === 'hiking' && (
        <>
          <path d="M3 19l6-10 4 5.5 3-4.5 5 9H3z" fill="currentColor" fillOpacity={0.2} />
          <path d="M15.5 7V3.5l3 1.2-3 1.3" />
        </>
      )}
      {kind === 'walking' && (
        <>
          <ellipse cx="8.5" cy="8.5" rx="2.2" ry="3.5" fill="currentColor" fillOpacity={0.22} />
          <ellipse cx="15.5" cy="14.5" rx="2.2" ry="3.5" fill="currentColor" fillOpacity={0.22} />
          <circle cx="8.5" cy="14.2" r="1.1" />
          <circle cx="15.5" cy="20.2" r="1.1" />
        </>
      )}
      {kind === 'meditation' && (
        <>
          <circle cx="12" cy="6" r="2" fill="currentColor" fillOpacity={0.22} />
          <path
            d="M12 10c-3 2-4.5 5-4.5 7.5 2.5.8 6.5.8 9 0C16.5 15 15 12 12 10z"
            fill="currentColor"
            fillOpacity={0.18}
          />
          <path d="M4.5 16.5c2-1 3.8-.5 5 .8M19.5 16.5c-2-1-3.8-.5-5 .8" />
        </>
      )}
      {kind === 'breathwork' && (
        <>
          <path d="M4 9h10.5a2.5 2.5 0 1 0-2.5-2.5" />
          <path d="M3 13h14.5a2.5 2.5 0 1 1-2.5 2.5" />
          <path d="M5 17h7.5a2 2 0 1 1-2 2" />
        </>
      )}
      {kind === 'other' && (
        <>
          <circle cx="12" cy="12" r="8.5" fill="currentColor" fillOpacity={0.18} />
          <path d="M12 7.5v4.8l3.2 2" />
        </>
      )}
    </svg>
  )
}
