/** 单次运动训练详情页（六类模板：跑步 / 室内有氧 / HIIT / 力量 / 游泳 / 其他）。 */
import { useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { fmtDurationClock, todayISO } from '../../lib/date'
import { useTrainingDetail } from '../../hooks/trainingQueries'
import type { ActivityDetail, DetailTemplate, ExerciseDetailInfo, MetricRow, MuscleRegion, SegmentRow, SwimmingData } from '../../api/training'
import { ExerciseDetailPanel } from '../../components/training/ExerciseDetailPanel'
import { HrSeriesChart, HrZoneChart, SegmentExerciseContent, StrengthTimelineView } from '../../components/training/TrainingCharts'
import { MuscleFigure } from '../../components/training/MuscleFigure'
import { SportIcon } from '../../components/ui/SportIcon'
import { sportColor } from '../../lib/sports'

const Card = ({ title, children }: { title: string; children: ReactNode }) => (
  <section className="hs-card"><h2 className="hs-section-title mb-3">{title}</h2>{children}</section>
)

const MetricsTable = ({ rows }: { rows: MetricRow[] }) => (
  <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-[var(--hs-fs-small)]">
    {rows.map((r) => (
      <div key={r.label} className="contents">
        <dt className="whitespace-nowrap" style={{ color: 'var(--hs-ink-4)' }}>{r.label}</dt>
        <dd className="font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>{r.value}</dd>
      </div>
    ))}
  </dl>
)

const fmtPace = (distM?: number | null, durSec?: number | null) => {
  if (!distM || !durSec || distM <= 10 || durSec <= 0) return '—'
  const spk = Math.round(durSec / (distM / 1000))
  return `${Math.floor(spk / 60)}'${String(spk % 60).padStart(2, '0')}"/km`
}

function LapSegmentTable({ segments }: { segments: SegmentRow[] }) {
  if (!segments.length) return <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次无分段数据</p>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-[var(--hs-fs-small)]">
        <thead><tr style={{ color: 'var(--hs-ink-4)' }}>{['分段', '内容', '用时', '距离', '配速', '平均心率'].map((h) => <th key={h} className="py-1.5 pr-3 whitespace-nowrap font-semibold">{h}</th>)}</tr></thead>
        <tbody>
          {segments.map((s, i) => (
            <tr key={i} className="border-t" style={{ borderColor: 'var(--hs-border)' }}>
              <td className="py-1.5 pr-3 tabular-nums" style={{ color: 'var(--hs-ink-3)' }}>{s.index ?? i + 1}</td>
              <td className="py-1.5 pr-3 font-semibold" style={{ color: 'var(--hs-ink)' }}>{s.label ?? '分段'}</td>
              <td className="py-1.5 pr-3 whitespace-nowrap tabular-nums">{fmtDurationClock(s.duration_sec)}</td>
              <td className="py-1.5 pr-3 whitespace-nowrap tabular-nums">
                {s.distance_m != null ? (s.distance_m >= 1000 ? `${(s.distance_m / 1000).toFixed(2)} km` : `${Math.round(s.distance_m)} m`) : '—'}
              </td>
              <td className="py-1.5 pr-3 whitespace-nowrap tabular-nums">{fmtPace(s.distance_m, s.duration_sec)}</td>
              <td className="py-1.5 whitespace-nowrap tabular-nums">{s.avg_hr != null ? `${s.avg_hr} bpm` : '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function MuscleTable({ rows, exerciseDetails, onSelectExercise }: { rows: NonNullable<ActivityDetail['muscle_table']>; exerciseDetails?: Record<string, ExerciseDetailInfo>; onSelectExercise?: (key: string) => void }) {
  if (!rows.length) return <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次无肌群数据</p>
  const keyByZh = new Map<string, string>()
  for (const item of Object.values(exerciseDetails ?? {})) if (item.name_zh && !keyByZh.has(item.name_zh)) keyByZh.set(item.name_zh, item.key)
  const renderMoves = (moves: string[]) =>
    !moves.length ? '—' : moves.map((name, idx) => {
      const k = keyByZh.get(name)
      return (
        <span key={`${name}-${idx}`}>
          {idx > 0 && '、'}
          {k && onSelectExercise ? (
            <button type="button" className="underline decoration-dotted underline-offset-4 hover:opacity-80" onClick={() => onSelectExercise(k)} title="点击查看动作解析">{name}</button>
          ) : name}
        </span>
      )
    })
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-[var(--hs-fs-small)]">
        <thead><tr style={{ color: 'var(--hs-ink-4)' }}>{['训练肌群', '主要动作', '次要动作'].map((h) => <th key={h} className="py-1.5 font-semibold">{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.code} className="border-t" style={{ borderColor: 'var(--hs-border)' }}>
              <td className="py-1.5 font-semibold" style={{ color: 'var(--hs-ink)' }} title={r.en}>{r.zh}</td>
              <td className="py-1.5">{renderMoves(r.primary_moves ?? [])}</td>
              <td className="py-1.5">{renderMoves(r.secondary_moves ?? [])}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function SwimmingSection({ data }: { data?: SwimmingData }) {
  if (!data) return null
  const rows: MetricRow[] = [
    { label: '游泳距离', value: data.distance_m != null ? `${data.distance_m} m` : '—' },
    { label: '泳池长度', value: data.pool_length_m != null ? `${data.pool_length_m} m` : '—' },
    { label: '划水次数', value: data.strokes != null ? String(data.strokes) : '—' },
    { label: '泳姿', value: data.stroke_types?.length ? data.stroke_types.join('、') : '—' },
    { label: '平均 SWOLF', value: data.average_swolf != null ? String(data.average_swolf) : '—' },
  ]
  const lengths = data.lengths ?? []
  return (
    <Card title="游泳专属指标">
      <MetricsTable rows={rows} />
      {lengths.length > 0 && (
        <div className="mt-4">
          <h3 className="hs-label mb-2">分段时间</h3>
          <div className="flex flex-wrap gap-2">
            {lengths.slice(0, 40).map((l, i) => (
              <span key={i} className="rounded-[var(--hs-r-sm)] border px-2 py-1 text-[var(--hs-fs-micro)]" style={{ borderColor: 'var(--hs-border)', color: 'var(--hs-ink-3)' }}>
                {l.stroke ?? '分段'} · {l.duration_sec}s{l.strokes != null && ` · ${l.strokes} 次`}
              </span>
            ))}
          </div>
        </div>
      )}
    </Card>
  )
}

function DetailBody({ activity }: { activity: ActivityDetail }) {
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const t: DetailTemplate = activity.template
  const cardio = t === 'running' || t === 'indoor_cardio' || t === 'hiit'
  const details = activity.exercise_details ?? {}
  const detailItems = Object.values(details)
  const z = activity.hr_zones
  const rd = activity.running_dynamics
  const rdItems = rd ? [
    ['跑步效率 EF', rd['ef'] != null ? Number(rd['ef']).toFixed(3) : '—'],
    ['Pa:HR 有氧解耦', rd['decoupling_pct'] != null ? `${Number(rd['decoupling_pct']).toFixed(1)}%` : '样本 <35min'],
    ['双脚均值步频', (rd['cadence_avg'] != null ? `${Number(rd['cadence_avg']).toFixed(0)} spm` : '—') + (rd['cadence_176_pct'] != null ? ` (>=176: ${Math.round(Number(rd['cadence_176_pct']) * 100)}%)` : '')],
    ['60s 心率回落 (HRR60)', rd['hrr60_bpm'] != null ? `-${rd['hrr60_bpm']} bpm` : '—'],
    ['1mi 次极量 eVO2max', rd['submax_1mi_vo2max'] != null ? `${Number(rd['submax_1mi_vo2max']).toFixed(1)} ml/kg/min` : '—'],
  ] : []

  return (
    <div className="space-y-4">
      <Card title="训练指标"><MetricsTable rows={activity.metrics ?? []} /></Card>
      {cardio && (
        <>
          <Card title="心率区间">
            <HrZoneChart stats={z} state={activity.hr_data_state} />
            <p className="mt-3 text-[var(--hs-fs-micro)] leading-relaxed" style={{ color: 'var(--hs-ink-4)' }}>
              按 Karvonen 五区（HRmax {z.max_hr} / HRrest {z.rest_hr}）由逐秒心率重算。
              {z.below_zone_seconds > 0 && ` 低于热身恢复区下界 ${z.below_zone_seconds} 秒未计入。`}
              {z.missing_seconds > 0 && ` 心率缺失 ${z.missing_seconds} 秒未补 0，单独披露。`}
            </p>
          </Card>
          <Card title="训练效果">
            <div className="space-y-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-2)' }}>
              <div>训练效果：<b style={{ color: 'var(--hs-ink)' }}>{activity.training_effect.label}</b></div>
              {activity.training_effect.aerobic && <div>有氧：{activity.training_effect.aerobic}</div>}
              {activity.training_effect.anaerobic && <div>无氧：{activity.training_effect.anaerobic}</div>}
            </div>
          </Card>
          <Card title="时间—心率"><HrSeriesChart points={activity.hr_series ?? []} state={activity.hr_data_state} /></Card>
          <Card title="训练分段">
            {t === 'hiit' ? (
              !(activity.segments ?? []).length ? <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次无分段数据</p> : (
                <ul className="space-y-1.5 text-[var(--hs-fs-small)]">
                  {(activity.segments ?? []).map((s, i) => <li key={i}><SegmentExerciseContent seg={s} exerciseDetails={details} onSelectExercise={setSelectedKey} /></li>)}
                </ul>
              )
            ) : <LapSegmentTable segments={activity.segments ?? []} />}
          </Card>
        </>
      )}

      {t === 'running' && rd && (
        <Card title="室外跑步动力学（跑力 · 解耦 · 步频 · 恢复）">
          <div className="grid grid-cols-2 gap-2 text-[var(--hs-fs-small)] sm:grid-cols-3">
            {rdItems.map(([label, val]) => (
              <div key={label} className="rounded-[var(--hs-r-sm)] border p-2.5" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)' }}>
                <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>{label}</div>
                <div className="mt-0.5 font-semibold tabular-nums" style={{ color: 'var(--hs-ink)' }}>{val}</div>
              </div>
            ))}
          </div>
        </Card>
      )}

      {t === 'strength' && (
        <div className="space-y-4">
          <Card title="训练时间轴">
            {activity.timeline ? (
              <StrengthTimelineView timeline={activity.timeline} exerciseDetails={details} onSelectExercise={setSelectedKey} />
            ) : detailItems.length > 0 ? (
              <div className="space-y-2">
                <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次缺逐组 FIT 明细，以下为汇总动作清单（点击可查看动作解析与肌群）：</p>
                <div className="flex flex-wrap gap-2">
                  {detailItems.map((ex) => <button key={ex.key} type="button" className="hs-btn text-[var(--hs-fs-small)]" onClick={() => setSelectedKey(ex.key)}>{ex.name_zh}</button>)}
                </div>
              </div>
            ) : <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次无逐组数据</p>}
          </Card>
          <Card title="训练肌群"><MuscleTable rows={activity.muscle_table ?? []} exerciseDetails={details} onSelectExercise={setSelectedKey} /></Card>
          <Card title="肌肉热力图">
            {activity.muscles?.length ? <MuscleFigure regions={activity.muscles as MuscleRegion[]} /> : <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>本次无肌群数据</p>}
          </Card>
        </div>
      )}

      {t === 'swimming' && <SwimmingSection data={activity.swimming ?? undefined} />}
      <ExerciseDetailPanel exercise={selectedKey ? details[selectedKey] ?? null : null} onClose={() => setSelectedKey(null)} />
    </div>
  )
}

export default function TrainingDetailPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const date = params.get('date') ?? todayISO()
  const rawSeq = Number(params.get('seq') ?? 1)
  const seq = Number.isFinite(rawSeq) && rawSeq >= 1 ? Math.floor(rawSeq) : 1
  const ym = params.get('ym') ?? date.slice(0, 7)
  const type = params.get('type') ?? 'all'
  const { data, isLoading, isError } = useTrainingDetail(date, seq)

  const calendarHref = `/training?${new URLSearchParams({ ym, type }).toString()}`
  const goto = (nextDate: string, nextSeq: number) =>
    navigate(`/training/detail?${new URLSearchParams({ date: nextDate, seq: String(nextSeq), ym, type }).toString()}`)

  return (
    <div className="mx-auto px-4 sm:px-6" style={{ maxWidth: 920 }}>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <button type="button" className="hs-btn" onClick={() => navigate(calendarHref)}>← 返回日历</button>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <button type="button" className="hs-btn" disabled={!data || seq <= 1} onClick={() => goto(date, seq - 1)}>← 上一条</button>
          <button type="button" className="hs-btn" disabled={!data || seq >= data.total} onClick={() => goto(date, seq + 1)}>下一条 →</button>
        </div>
      </div>

      {isLoading && <div className="hs-card">加载中…</div>}
      {isError && <div className="hs-card text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>详情数据不可用，请返回日历重试。</div>}

      {data && (
        <>
          <div className="hs-card mb-4">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              {data.activity && (
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--hs-r-sm)] border" style={{ borderColor: sportColor(data.activity.type), background: `${sportColor(data.activity.type)}16` }}>
                  <SportIcon sport={data.activity.type} size={18} color={sportColor(data.activity.type)} />
                </span>
              )}
              <h1 className="hs-section-title">{date}</h1>
              <span className="text-[var(--hs-fs-small)] font-semibold" style={{ color: 'var(--hs-ink-3)' }}>{data.activity?.label ?? '训练'} · {data.activity?.name ?? ''}</span>
            </div>
            {data.has_training && <p className="mt-1.5 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>第 {data.seq} 次训练 / 共 {data.total} 次</p>}
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button type="button" className="hs-btn" onClick={() => goto(data.prev_date, 1)}>← 上一天</button>
              <button type="button" className="hs-btn" onClick={() => goto(data.next_date, 1)}>下一天 →</button>
            </div>
          </div>

          {data.activity ? <DetailBody key={data.activity.activity_id} activity={data.activity} /> : (
            <div className="hs-card text-center">
              <p className="text-[var(--hs-fs-body)] font-semibold" style={{ color: 'var(--hs-ink)' }}>这一天没有训练记录</p>
              <p className="mt-1 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>可以用上一天 / 下一天继续浏览，或返回日历。</p>
              <button type="button" className="hs-btn mt-3" onClick={() => navigate(calendarHref)}>返回日历</button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
