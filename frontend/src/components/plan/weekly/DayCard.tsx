/**
 * 单张训练日卡片（可拖动互换）。
 *
 * 卡片必备五项：名称、类型、目标、强度、时长（名称与时长醒目）。
 * 拖动状态由父组件持有（需要跨卡片判断 from/over），这里只做展示与事件上报。
 */
import type { WeekPlanCard, WeekPlanDay } from '../../../api/types'
import { Chip } from '../../../components/ui/badges'
import { CONFLICT_KIND_LABEL } from '../../../lib/reports'
import { sportLabel } from '../../../lib/sports'
import { durationText, goalText, type FullSession } from './format'

export interface ConflictMark {
  hard: boolean
  kinds: Set<string>
}

interface Props {
  day: WeekPlanDay
  card?: WeekPlanCard
  conflict?: ConflictMark
  locked?: boolean
  isOpen: boolean
  isDragging: boolean
  isDragOver: boolean
  /** 是否已有某张卡正在被拖动——决定本卡是否可作为放置目标 */
  hasDragSource: boolean
  onDragStart: (date: string) => void
  onDragEnd: () => void
  onDragOver: (date: string) => void
  onDragLeave: (date: string) => void
  onDrop: (from: string, to: string) => void
  onClick: (date: string) => void
  onToggleRest?: (date: string) => void
}

function strengthRestText(s: FullSession): string {
  const rests = (s.strength ?? []).map((st) => st.rest_sec).filter((x) => typeof x === 'number' && x > 0)
  if (rests.length === 0) return '19:30前'
  const lo = Math.min(...rests)
  const hi = Math.max(...rests)
  return lo === hi ? `19:30前 · 休${lo}s` : `19:30前 · 休${lo}–${hi}s`
}

export function DayCard({
  day,
  card,
  conflict,
  locked = false,
  isOpen,
  isDragging,
  isDragOver,
  hasDragSource,
  onDragStart,
  onDragEnd,
  onDragOver,
  onDragLeave,
  onDrop,
  onClick,
  onToggleRest,
}: Props) {
  const session = day.session as FullSession | null | undefined
  const canDrag = !locked && Boolean(session)
  const totalStrengthSets =
    session?.sport === 'strength' && session.strength
      ? session.strength.reduce((sum, st) => sum + (st.sets || 0), 0)
      : 0

  return (
    <div className="flex h-full min-w-0 flex-col gap-1">
      <div
        draggable={canDrag}
        onDragStart={(e) => {
          if (!canDrag) return
          onDragStart(day.date)
          e.dataTransfer.effectAllowed = 'move'
          e.dataTransfer.setData('text/plain', day.date)
        }}
        onDragEnd={onDragEnd}
        onDragOver={(e) => {
          if (locked) return
          e.preventDefault()
          if (hasDragSource) onDragOver(day.date)
        }}
        onDragLeave={() => {
          if (!locked) onDragLeave(day.date)
        }}
        onDrop={(e) => {
          if (locked) return
          e.preventDefault()
          const from = e.dataTransfer.getData('text/plain')
          if (from) onDrop(from, day.date)
        }}
        onClick={() => onClick(day.date)}
        className={[
          'flex h-full flex-col justify-between select-none overflow-hidden rounded-[var(--hs-r)] border p-2.5 transition-all duration-200',
          isDragging ? 'hs-dragging' : '',
          isDragOver ? 'hs-drag-over' : '',
          canDrag ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer',
        ].join(' ')}
        style={{
          borderColor: conflict?.hard
            ? 'var(--hs-p1)'
            : conflict
              ? 'var(--hs-p2)'
              : 'var(--hs-border)',
          background: session ? 'var(--hs-surface)' : 'var(--hs-surface-2)',
          boxShadow: isOpen ? '0 2px 12px -6px rgba(31,94,255,.5)' : undefined,
          minHeight: 156,
        }}
        title={
          session
            ? locked
              ? '已锁定为最终计划；点击展开处方'
              : '拖动可与其他日期互换；点击展开处方'
            : '休息日'
        }
      >
        {session ? (
          <>
            <div>
              <div
                className="break-words text-[var(--hs-fs-small)] font-bold leading-snug"
                style={{ color: 'var(--hs-ink)' }}
              >
                {session.name}
              </div>
              <div className="mt-1 flex flex-wrap gap-1 [&>span]:min-w-0">
                <Chip tone="accent">{sportLabel(session.sport) ?? session.sport}</Chip>
                {session.sport !== 'strength' && session.target_hr_zone && (
                  <Chip tone="neutral">{session.target_hr_zone}</Chip>
                )}
                {session.sport === 'strength' && session.strength && (
                  <>
                    <Chip tone="neutral">
                      {session.strength.length} 动作 · {totalStrengthSets} 组
                    </Chip>
                    <Chip tone="neutral">{strengthRestText(session)}</Chip>
                  </>
                )}
              </div>
              <div
                className="mt-1 break-words text-[var(--hs-fs-micro)] leading-snug"
                style={{ color: 'var(--hs-ink-3)' }}
              >
                目标：{goalText(session)}
              </div>
            </div>

            <div className="mt-1.5 space-y-1">
              <div className="flex items-center justify-between gap-1">
                <span
                  className="text-[var(--hs-fs-h2)] font-bold tabular-nums"
                  style={{ color: 'var(--hs-accent-ink)' }}
                >
                  {durationText(session)}
                </span>
                {!locked && onToggleRest && (
                  <button
                    type="button"
                    className="rounded border px-1.5 py-0.5 text-[11px] font-medium transition hover:bg-[var(--hs-surface-2)]"
                    style={{ borderColor: 'var(--hs-border)', color: 'var(--hs-ink-3)' }}
                    onClick={(e) => {
                      e.stopPropagation()
                      onToggleRest(day.date)
                    }}
                  >
                    设为休息日
                  </button>
                )}
              </div>
              {conflict && (
                <div className="flex flex-wrap gap-1 [&>span]:min-w-0">
                  {[...conflict.kinds].map((k) => (
                    <Chip key={k} tone={conflict.hard ? 'p1' : 'p2'}>
                      {CONFLICT_KIND_LABEL[k] ?? k}
                    </Chip>
                  ))}
                </div>
              )}
              {card?.is_adjusted && (
                <div>
                  <Chip tone="p2">{card.badge ?? '日报已调整'}</Chip>
                </div>
              )}
              {day.note && (
                <p className="text-[11px] leading-snug" style={{ color: 'var(--hs-ink-4)' }}>
                  {day.note}
                </p>
              )}
            </div>
          </>
        ) : (
          <div className="flex h-full flex-col justify-between">
            <div
              className="flex flex-1 flex-col items-center justify-center gap-1.5 text-center"
              style={{ color: 'var(--hs-ink-4)' }}
            >
              <span className="text-[var(--hs-fs-small)] font-medium">休息日</span>
              {!locked && onToggleRest && day.original_session && (
                <button
                  type="button"
                  className="rounded border px-2 py-0.5 text-[11px] font-medium transition hover:bg-[var(--hs-surface)]"
                  style={{ borderColor: 'var(--hs-border-strong)', color: 'var(--hs-accent-ink)' }}
                  onClick={(e) => {
                    e.stopPropagation()
                    onToggleRest(day.date)
                  }}
                >
                  恢复原课
                </button>
              )}
            </div>
            {day.note && (
              <p className="mt-1 text-[11px] leading-snug" style={{ color: 'var(--hs-ink-4)' }}>
                {day.note}
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
