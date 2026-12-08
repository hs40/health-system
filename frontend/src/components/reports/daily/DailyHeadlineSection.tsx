/**
 * 日报「顶部 · 当日结论」区块（纯展示）。
 *
 * 从 `DailyPage` 抽出：结论由规则化即时生成（`buildHeadline`），此处只负责渲染
 * 与把「重新分析」动作回调出去，不持有任何请求或状态。
 */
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

export function DailyHeadlineSection({
  report,
  headline,
  weekPlanDay,
  weekPlanStatus,
  onReanalyze,
  busy,
}: Props) {
  const session = weekPlanDay?.session
  const isRest = Boolean(weekPlanDay && !session)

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
              <li
                key={r}
                className="flex gap-1.5 text-[var(--hs-fs-small)] leading-snug"
                style={{ color: 'var(--hs-ink-2)' }}
              >
                <span style={{ color: 'var(--hs-ink-4)' }}>·</span>
                {r}
              </li>
            ))}
          </ul>
        </div>

        <div className="flex flex-col items-start gap-2">
          <RiskBadge priority={report.risk?.priority} />
          <DataQualityBadge
            state={report.risk?.data_state}
            limitationCount={report.limitations?.length ?? 0}
          />
          <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
            规则 {report.risk?.rule_version ?? '—'} · 报告 v{report.version}
          </span>
        </div>
      </div>

      <QualityAlertBar
        state={report.risk?.data_state}
        limitations={report.limitations ?? []}
      />

      <div className="hs-divider" />

      {/* 今日训练安排 */}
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
            <Link to="/plan12w" className="hs-btn">
              前往 12 周计划 →
            </Link>
            {report.today_plan_id && (
              <button className="hs-btn" onClick={onReanalyze} disabled={busy}>
                重新分析
              </button>
            )}
          </div>
        </div>

        {session ? (
          <div
            className="rounded-[var(--hs-r-sm)] border p-3"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>
                {session.name}
              </div>
              <Chip tone="accent">{sportLabel(session.sport)}</Chip>
            </div>
            <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
              {session.duration_min ? `计划时长 ${session.duration_min} min` : '按分步处方执行'}
              {session.target_hr_zone ? ` · 目标心率 ${session.target_hr_zone}` : ''}
              {weekPlanDay?.is_night_shift ? ' · 夜班日降负荷编排' : ''}
              {report.today_plan_id ? ` · 计划号 ${String(report.today_plan_id)}` : ''}
            </p>
          </div>
        ) : isRest ? (
          <div
            className="rounded-[var(--hs-r-sm)] border p-3"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
          >
            <div className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>
              主动休息日
            </div>
            <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
              本周课表今日安排休息恢复（可做轻度拉伸或散步）。
            </p>
          </div>
        ) : report.today_plan_id ? (
          <div
            className="rounded-[var(--hs-r-sm)] border p-3"
            style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}
          >
            <div className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>
              {String(report.today_plan_id)}
            </div>
            <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              完整处方见「12 周计划」页；此处展示当日计划编号。
            </p>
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
