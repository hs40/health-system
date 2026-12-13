/** 力量 / HIIT 动作解析弹窗面板（复用 Modal）。 */
import { useEffect, useState } from 'react'
import type { ExerciseDetailInfo } from '../../api/training'
import { Modal } from '../Modal'

export function ExerciseDetailPanel({ exercise, onClose }: { exercise: ExerciseDetailInfo | null; onClose: () => void }) {
  const [imgFailed, setImgFailed] = useState(false)
  useEffect(() => setImgFailed(false), [exercise?.key])
  if (!exercise) return null

  const primary = exercise.primary_muscles ?? []
  const secondary = exercise.secondary_muscles ?? []
  const equipments = exercise.equipments_zh ?? []
  const steps = exercise.steps ?? []
  const tips = exercise.tips ?? []

  return (
    <Modal
      title={exercise.name_zh}
      subtitle={`${exercise.name_en} · ${exercise.key}`}
      size="xl"
      backdropStyle={{ background: 'rgba(15, 23, 42, 0.55)', backdropFilter: 'blur(3px)' }}
      onClose={onClose}
    >
      {(exercise.difficulty || equipments.length > 0) && (
        <div className="flex flex-wrap gap-1.5">
          {exercise.difficulty && (
            <span
              className="rounded-full border px-2.5 py-0.5 text-[var(--hs-fs-micro)] font-semibold"
              style={{ borderColor: 'var(--hs-accent)', background: 'var(--hs-accent-soft)', color: 'var(--hs-accent)' }}
            >
              难度：{exercise.difficulty}
            </span>
          )}
          {equipments.map((eq) => (
            <span
              key={eq}
              className="rounded-full border px-2.5 py-0.5 text-[var(--hs-fs-micro)]"
              style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-3)' }}
            >
              器材：{eq}
            </span>
          ))}
        </div>
      )}

      {exercise.image_url && !imgFailed && (
        <div className="mt-4 overflow-hidden rounded-[var(--hs-r-sm)] border" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
          <img
            src={exercise.image_url}
            alt={exercise.name_zh}
            className="mx-auto max-h-56 w-full object-contain"
            loading="lazy"
            onError={() => setImgFailed(true)}
          />
        </div>
      )}

      {(primary.length > 0 || secondary.length > 0) && (
        <div className="mt-4 space-y-2">
          {(
            [
              ['主要肌群：', primary, true],
              ['次要肌群：', secondary, false],
            ] as const
          ).map(
            ([label, list, isPrimary]) =>
              list.length > 0 && (
                <div key={label} className="flex flex-wrap items-center gap-1.5 text-[var(--hs-fs-micro)]">
                  <span className="font-semibold" style={{ color: 'var(--hs-ink-3)' }}>{label}</span>
                  {list.map((m) => (
                    <span
                      key={m.code}
                      className={`rounded-[var(--hs-r-sm)] px-2 py-0.5 ${isPrimary ? 'font-semibold' : 'border'}`}
                      style={
                        isPrimary
                          ? { background: 'var(--hs-accent-soft)', color: 'var(--hs-accent)' }
                          : { borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }
                      }
                      title={m.en}
                    >
                      {m.zh}
                    </span>
                  ))}
                </div>
              ),
          )}
        </div>
      )}

      {exercise.description && (
        <div className="mt-4">
          <h4 className="hs-label mb-1">动作说明</h4>
          <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>{exercise.description}</p>
        </div>
      )}

      {steps.length > 0 && (
        <div className="mt-4">
          <h4 className="hs-label mb-1.5">动作步骤</h4>
          <ol className="list-decimal space-y-1.5 pl-5 text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
            {steps.map((s, idx) => <li key={idx}>{s}</li>)}
          </ol>
        </div>
      )}

      {tips.length > 0 && (
        <div className="mt-4">
          <h4 className="hs-label mb-1.5">注意事项</h4>
          <ul className="list-disc space-y-1 pl-5 text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-3)' }}>
            {tips.map((t, idx) => <li key={idx}>{t}</li>)}
          </ul>
        </div>
      )}

      {!exercise.description && steps.length === 0 && tips.length === 0 && (
        <p className="mt-4 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
          Garmin 官方暂未提供该动作的图文分步解析，以上展示其标准肌群与器械归属。
        </p>
      )}
    </Modal>
  )
}
