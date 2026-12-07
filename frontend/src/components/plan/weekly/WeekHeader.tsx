/** 周计划表头：星期一…日 + 日期 + 只读夜班标记（固定行，不随拖动改变）。 */
import type { WeekPlanDay } from '../../../api/types'
import { Chip } from '../../../components/ui/badges'
import { parseISO, todayISO, WEEKDAYS } from '../../../lib/date'

interface Props {
  days: WeekPlanDay[]
}

export function WeekHeader({ days }: Props) {
  const today = todayISO()

  return (
    <div
      className="grid border-b pb-2"
      style={{
        borderColor: 'var(--hs-border)',
        gridTemplateColumns: 'repeat(7, minmax(0, 1fr))',
        gap: 'var(--hs-gap-sm)',
      }}
    >
      {days.map((d, i) => {
        const isToday = d.date === today
        const parsed = parseISO(d.date)
        return (
          <div key={`h-${d.date}`} className="min-w-0 px-1">
            <div
              className="whitespace-nowrap text-[var(--hs-fs-h3)] font-bold leading-tight"
              style={{ color: isToday ? 'var(--hs-accent)' : 'var(--hs-ink)' }}
            >
              {WEEKDAYS[i] ?? d.date}
            </div>
            <div
              className="whitespace-nowrap text-[var(--hs-fs-micro)] font-semibold"
              style={{ color: 'var(--hs-ink-3)' }}
            >
              {parsed.getMonth() + 1}月{parsed.getDate()}日
            </div>
            {d.is_night_shift && (
              <div className="mt-1">
                <Chip tone="p2">夜班</Chip>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
