/** 周期报告共享外壳与共用区块（周报 / 月报）。 */
import type { ReactNode } from 'react'
import { Metric, Page, Section } from '../ui/layout'
import { DateNav } from '../ui/DateNav'
import { TierNav, type TierItem } from '../ui/TierNav'
import { PointPopover, type PointDetail } from '../ui/PointPopover'
import type { ChartPoint } from '../ui/Chart'
import { sportLabel } from '../../lib/sports'
import { LoadAcwrChart, MultiRecoveryChart, type SeriesDay } from './shared'

export function PeriodReportShell({
  title,
  subtitle,
  mode,
  value,
  onChange,
  marked,
  notice,
  errorText,
  isLoading,
  showEmpty,
  emptyTitle,
  emptyText,
  generating,
  onGenerate,
  hasReport,
  tiers,
  detail,
  onCloseDetail,
  children,
}: {
  title: string
  subtitle: string
  mode: 'weekly' | 'monthly'
  value: string
  onChange: (next: string) => void
  marked: Set<string>
  notice?: string
  errorText?: string | null
  isLoading: boolean
  showEmpty: boolean
  emptyTitle: string
  emptyText: string
  generating: boolean
  onGenerate: () => void
  hasReport: boolean
  tiers: TierItem[]
  detail: PointDetail | null
  onCloseDetail: () => void
  children: ReactNode
}) {
  return (
    <Page>
      <div className="grid grid-cols-1 gap-[var(--hs-gap)] lg:grid-cols-[1fr_120px]">
        <div className="min-w-0 space-y-[var(--hs-gap)]">
          <header className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-baseline gap-2">
              <h1 className="text-[var(--hs-fs-h1)] font-bold tracking-tight" style={{ color: 'var(--hs-ink)' }}>{title}</h1>
              <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>{subtitle}</span>
            </div>
            <DateNav mode={mode} value={value} onChange={onChange} marked={marked} notice={notice} />
          </header>

          {errorText && (
            <Section title="操作或读取失败">
              <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>{errorText}</p>
            </Section>
          )}

          {isLoading && <div className="hs-card hs-skeleton h-40" />}

          {showEmpty && (
            <div className="hs-card">
              <div className="hs-section-title">{emptyTitle}</div>
              <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>{emptyText}</p>
              <div className="mt-3 flex gap-2">
                <button className="hs-btn hs-btn-primary" onClick={onGenerate} disabled={generating}>
                  {generating ? '生成中…' : '立即生成'}
                </button>
              </div>
            </div>
          )}

          {hasReport && children}
        </div>
        {hasReport && <TierNav items={tiers} />}
      </div>
      <PointPopover detail={detail} onClose={onCloseDetail} />
    </Page>
  )
}

/** 周报/月报共用的「专项负荷 + ACWR 图」区块。 */
export function PeriodLoadSection({
  id,
  title,
  hint,
  bySport,
  extraMetric,
  emptySportText,
  days,
  onPointClick,
}: {
  id: string
  title: string
  hint: string
  bySport: Record<string, number>
  extraMetric?: ReactNode
  emptySportText?: string
  days: SeriesDay[]
  onPointClick: (p: ChartPoint) => void
}) {
  return (
    <Section id={id} title={title} hint={hint}>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {Object.entries(bySport).map(([k, v]) => (
          <Metric key={k} label={sportLabel(k) ?? k} value={v} unit="分" size="sm" />
        ))}
        {extraMetric}
        {emptySportText && Object.keys(bySport).length === 0 && (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>{emptySportText}</p>
        )}
      </div>
      <LoadAcwrChart days={days} onPointClick={onPointClick} />
    </Section>
  )
}

/** 周报/月报共用的「睡眠与恢复趋势」区块。 */
export function PeriodRecoverySection({
  id,
  hint,
  topSlot,
  footerText,
  rec,
}: {
  id: string
  hint?: string
  topSlot?: ReactNode
  footerText?: string
  rec: {
    rhr: { date: string; value: number | null }[]
    hrv: { date: string; value: number | null }[]
    sleep: { date: string; value: number | null }[]
  }
}) {
  return (
    <Section id={id} title="睡眠与恢复趋势" hint={hint}>
      {topSlot}
      <MultiRecoveryChart
        rhr={rec.rhr}
        hrv={rec.hrv}
        secondary={{ label: '睡眠时长', unit: 'h', color: '#2563eb', points: rec.sleep, min: 0, max: 11 }}
      />
      {footerText && <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>{footerText}</p>}
    </Section>
  )
}
