/** 日报「顶部 · 当日结论」区块（纯展示）。 */
import { Link } from 'react-router-dom'
import type { DailyReport, WeekPlanDay } from '../../../api/types'
import type { Headline } from '../../../lib/headline'
import { sportLabel } from '../../../lib/sports'
import { Section } from '../../../components/ui/layout'
import { Chip, DataQualityBadge, QualityAlertBar, RiskBadge } from '../../../components/ui/badges'

export type { Headline }

const TONE_COLOR: Record<Headline['tone'], string> = {
  risk: 'var(--hs-p1)',
  warn: 'var(--hs-p2)',
  good: 'var(--hs-p4)',
  default: 'var(--hs-ink)',
}
const PLAN_STATUS_LABEL: Record<string, string> = {
  draft: '待确认草稿',
  confirmed: '已确认',
  uploaded: '已同步至佳明',
}

interface Props {
  report: DailyReport
  headline: Headline
  weekPlanDay?: WeekPlanDay | null
  weekPlanStatus?: string | null
  onReanalyze: () => void
  busy: boolean
}

export function DailyHeadlineSection({ report, headline, weekPlanDay, weekPlanStatus, onReanalyze, busy }: Props) {
  const session = weekPlanDay?.session
  const isRest = Boolean(weekPlanDay && !session)
  const planCard = session
    ? {
        title: session.name,
        chip: sportLabel(session.sport),
        sub: [
          session.duration_min ? `计划时长 ${session.duration_min} min` : '按分步处方执行',
          session.target_hr_zone && `目标心率 ${session.target_hr_zone}`,
          weekPlanDay?.is_night_shift && '夜班日降负荷编排',
          report.today_plan_id && `计划号 ${String(report.today_plan_id)}`,
        ]
          .filter(Boolean)
          .join(' · '),
        subColor: 'var(--hs-ink-3)',
      }
    : isRest
      ? { title: '主动休息日', sub: '本周课表今日安排休息恢复（可做轻度拉伸或散步）。', subColor: 'var(--hs-ink-3)' }
      : report.today_plan_id
        ? { title: String(report.today_plan_id), sub: '完整处方见「12 周计划」页；此处展示当日计划编号。', subColor: 'var(--hs-ink-4)' }
        : null

  const sseEvidence = ((report.risk?.evidence as Record<string, unknown> | undefined)?.['sse'] ?? null) as Record<string, unknown> | null
  const sseNotes = Array.isArray(sseEvidence?.['arbitration_notes']) ? (sseEvidence?.['arbitration_notes'] as string[]) : []
  const policyNotes = Array.isArray(sseEvidence?.['policy_notes']) ? (sseEvidence?.['policy_notes'] as string[]) : []
  const ssePrio = typeof sseEvidence?.['highest_priority'] === 'string' ? String(sseEvidence?.['highest_priority']) : null

  return (
    <Section>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-[240px] flex-1">
          <div className="hs-label">当日结论</div>
          <div
            className="mt-1 text-[var(--hs-fs-hero)] font-bold leading-tight tracking-tight"
            style={{ color: TONE_COLOR[headline.tone], fontSize: 'var(--hs-fs-h1)' }}
          >
            {headline.verdict}
          </div>
          <ul className="mt-2 space-y-1">
            {headline.reasons.map((r) => (
              <li key={r} className="flex gap-1.5 text-[var(--hs-fs-small)] leading-snug" style={{ color: 'var(--hs-ink-2)' }}>
                <span style={{ color: 'var(--hs-ink-4)' }}>·</span>{r}
              </li>
            ))}
          </ul>
          {(sseNotes.length > 0 || policyNotes.length > 0) && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
              {ssePrio && <Chip tone={ssePrio === 'P1' ? 'p1' : ssePrio === 'P2' ? 'p2' : ssePrio === 'P3' ? 'p3' : 'p4'}>SSE {ssePrio}</Chip>}
              {[...sseNotes, ...policyNotes].slice(0, 3).map((n, i) => (
                <span key={i} className="rounded border px-1.5 py-0.5" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>{n}</span>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-col items-start gap-2">
          <RiskBadge priority={report.risk?.priority} />
          <DataQualityBadge state={report.risk?.data_state} limitationCount={report.limitations?.length ?? 0} />
          <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            规则 {report.risk?.rule_version ?? '—'} · 报告 v{report.version}
          </span>
        </div>
      </div>

      <QualityAlertBar state={report.risk?.data_state} limitations={report.limitations ?? []} />
      <div className="hs-divider" />

      <div>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="hs-label">今日训练安排</span>
            {weekPlanStatus && (
              <Chip tone={weekPlanStatus === 'draft' ? 'p2' : 'p4'}>
                {PLAN_STATUS_LABEL[weekPlanStatus] ?? weekPlanStatus}
              </Chip>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Link to="/plan12w" className="hs-btn">前往 12 周计划 →</Link>
            {report.today_plan_id && (
              <button className="hs-btn" onClick={onReanalyze} disabled={busy}>重新分析</button>
            )}
          </div>
        </div>

        {planCard ? (
          <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>{planCard.title}</div>
              {planCard.chip && <Chip tone="accent">{planCard.chip}</Chip>}
            </div>
            <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: planCard.subColor }}>{planCard.sub}</p>
          </div>
        ) : (
          <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-3)' }}>
            {report.adjustment_reason
              ? `今日不生成计划：${report.adjustment_reason}`
              : '本周计划尚未确认，请先前往「12 周计划」点击「保存为最终计划」以传导至每日训练计划。'}
          </p>
        )}
      </div>
    </Section>
  )
}
