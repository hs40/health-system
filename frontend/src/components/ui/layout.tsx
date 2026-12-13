/** 基础排版、指标块与公共日期范围控件。 */
import type { CSSProperties, ReactNode } from 'react'
import clsx from 'clsx'
import { addDays, todayISO } from '../../lib/date'

export function Page({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={clsx('mx-auto w-full px-4 sm:px-6', className)} style={{ maxWidth: 'var(--hs-content-max)' }}>
      {children}
    </div>
  )
}

export function TierLabel({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <div id={id} className="mb-3 mt-2 flex items-center gap-2 scroll-mt-24">
      <span className="text-[10px] font-bold tracking-[0.18em]" style={{ color: 'var(--hs-ink-4)' }}>
        {children}
      </span>
      <span className="h-px flex-1" style={{ background: 'var(--hs-border)' }} />
    </div>
  )
}

export function Section({
  title,
  hint,
  right,
  children,
  id,
  className,
  flush,
}: {
  title?: ReactNode
  hint?: ReactNode
  right?: ReactNode
  children: ReactNode
  id?: string
  className?: string
  flush?: boolean
}) {
  return (
    <section id={id} className={clsx('hs-card scroll-mt-24', className)}>
      {(title || right) && (
        <header className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <div className="flex min-w-0 flex-col">
            {title && <h2 className="hs-section-title truncate">{title}</h2>}
            {hint && (
              <p className="mt-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
                {hint}
              </p>
            )}
          </div>
          {right}
        </header>
      )}
      <div className={flush ? '' : 'space-y-3'}>{children}</div>
    </section>
  )
}

export function Appendix({ title, children, id }: { title: ReactNode; children: ReactNode; id?: string }) {
  return (
    <div id={id} className="hs-appendix scroll-mt-24">
      <div
        className="mb-2 flex items-center gap-1.5 text-[var(--hs-fs-micro)] font-bold uppercase tracking-[0.1em]"
        style={{ color: 'var(--hs-ink-3)' }}
      >
        {title}
      </div>
      <div className="space-y-1.5 leading-relaxed">{children}</div>
    </div>
  )
}

export const Divider = ({ className }: { className?: string }) => <div className={clsx('hs-divider', className)} />

const TONE_COLOR = { risk: 'var(--hs-p1)', warn: 'var(--hs-p2)', good: 'var(--hs-p4)', default: 'var(--hs-ink)' } as const
const SIZE_FS = { lg: 'var(--hs-fs-hero)', md: 'var(--hs-fs-h1)', sm: '18px' } as const

export function Metric({
  label,
  value,
  unit,
  delta,
  deltaUnit,
  goodDirection = 'none',
  hint,
  size = 'md',
  tone = 'default',
  style,
}: {
  label: string
  value: ReactNode
  unit?: string
  delta?: number | null
  deltaUnit?: string
  goodDirection?: 'up' | 'down' | 'none'
  hint?: ReactNode
  size?: 'sm' | 'md' | 'lg'
  tone?: 'default' | 'risk' | 'good' | 'warn'
  style?: CSSProperties
}) {
  return (
    <div
      className="rounded-[var(--hs-r-sm)] border px-3 py-2.5"
      style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', ...style }}
    >
      <div className="hs-label">{label}</div>
      <div className="mt-1 flex items-baseline gap-1">
        <span
          style={{
            fontFamily: 'var(--hs-font-num)',
            fontSize: SIZE_FS[size],
            fontWeight: 650,
            letterSpacing: '-0.02em',
            lineHeight: 1.05,
            color: TONE_COLOR[tone],
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          {value ?? '—'}
        </span>
        {unit && (
          <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            {unit}
          </span>
        )}
      </div>
      {delta !== undefined && <Delta value={delta} unit={deltaUnit} goodDirection={goodDirection} />}
      {hint && (
        <div className="mt-1 text-[var(--hs-fs-micro)] leading-snug" style={{ color: 'var(--hs-ink-4)' }}>
          {hint}
        </div>
      )}
    </div>
  )
}

export function Delta({
  value,
  unit,
  goodDirection = 'none',
  suffix,
}: {
  value?: number | null
  unit?: string
  goodDirection?: 'up' | 'down' | 'none'
  suffix?: string
}) {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return (
      <span className="ml-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
        {suffix ?? '无上期对比'}
      </span>
    )
  }
  const up = value > 0
  const flat = value === 0
  const good = goodDirection === 'none' || flat ? null : goodDirection === 'up' ? up : !up
  const color = good === null ? 'var(--hs-ink-3)' : good ? 'var(--hs-p4)' : 'var(--hs-p1)'
  return (
    <span className="ml-1 text-[var(--hs-fs-micro)] font-semibold" style={{ color }} title="与上一等长周期对比">
      {flat ? '持平' : `${up ? '↑' : '↓'}${Math.abs(value).toFixed(Math.abs(value) < 1 ? 2 : 1)}`}
      {!flat && unit ? ` ${unit}` : ''}
    </span>
  )
}

/** 区间日期选择 + 快捷预设条（数据趋势页与训练负荷页共用）。 */
export function DateRangeBar({
  idPrefix,
  from,
  to,
  onChange,
  presets,
}: {
  idPrefix: string
  from: string
  to: string
  onChange: (from: string, to: string) => void
  presets: readonly { label: string; days: number }[]
}) {
  const today = todayISO()
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label className="hs-label" htmlFor={`${idPrefix}-from`}>从</label>
      <input id={`${idPrefix}-from`} type="date" value={from} onChange={(e) => onChange(e.target.value, to)} className="hs-input" />
      <label className="hs-label" htmlFor={`${idPrefix}-to`}>到</label>
      <input id={`${idPrefix}-to`} type="date" value={to} onChange={(e) => onChange(from, e.target.value)} className="hs-input" />
      <div className="flex gap-1">
        {presets.map((r) => {
          const active = to === today && from === addDays(today, -r.days)
          return (
            <button
              key={r.days}
              className={`hs-btn ${active ? 'hs-btn-active' : ''}`}
              onClick={() => onChange(addDays(today, -r.days), today)}
            >
              {r.label}
            </button>
          )
        })}
      </div>
    </div>
  )
}
