/** 日报「前一日运动训练回顾」内容表（只读 yesterday_training）。 */
import type { DailyReport } from '../../../api/types'
import { StatusDot } from '../../../components/ui/badges'
import { numOrNull } from '../../../lib/reports'
import { sportLabel } from '../../../lib/sports'
import { hhmm } from './format'

const HEADERS = ['运动类型', '训练内容', '时长', '负荷', '完成度'] as const
const CELL_CLS = 'border-b px-2 py-1.5'
const BD_STYLE = { borderColor: 'var(--hs-border)' }

const COMPLETION_LABEL: Record<string, string> = {
  completed: '已完成',
  adjustedCompleted: '调整后完成',
  partial: '部分完成',
  missed: '未完成',
  substituted: '替代完成',
  unplanned: '计划外训练',
}

const durationLabel = (a: Record<string, unknown>) =>
  numOrNull(a['duration_sec']) ? hhmm(a['duration_sec']) : numOrNull(a['duration_min']) ? `${a['duration_min']} 分钟` : '—'

export function DailyTrainingTable({ report }: { report: DailyReport }) {
  const yt = (report.yesterday_training ?? {}) as Record<string, unknown>
  const activities = (yt['activities'] ?? yt['items'] ?? []) as Record<string, unknown>[]
  if (activities.length === 0) {
    return <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>前一日无训练记录。</p>
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-[var(--hs-fs-small)]">
        <thead>
          <tr style={{ color: 'var(--hs-ink-4)' }}>
            {HEADERS.map((h) => (
              <th key={h} className={`${CELL_CLS} text-left font-semibold`} style={BD_STYLE}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {activities.map((a, i) => {
            const sport = String(a['sport'] ?? a['type'] ?? '—')
            const loadNum = a['load'] != null && Number.isFinite(Number(a['load'])) ? Number(a['load']).toFixed(1) : '—'
            const rawComp = a['completion'] != null ? String(a['completion']) : a['status'] != null ? String(a['status']) : ''
            return (
              <tr key={i} style={{ color: 'var(--hs-ink-2)' }}>
                <td className={CELL_CLS} style={BD_STYLE}>
                  <span className="inline-flex items-center gap-1.5">
                    <StatusDot tone="p3" />{sport === 'rest' ? '休息' : sportLabel(sport)}
                  </span>
                </td>
                <td className={CELL_CLS} style={BD_STYLE}>{String(a['name'] ?? a['title'] ?? '训练记录')}</td>
                <td className={CELL_CLS} style={BD_STYLE}>{durationLabel(a)}</td>
                <td className={`${CELL_CLS} font-semibold tabular-nums`} style={BD_STYLE}>{loadNum}</td>
                <td className={CELL_CLS} style={BD_STYLE}>{rawComp ? (COMPLETION_LABEL[rawComp] ?? rawComp) : '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
