/** 今日动态调课建议卡片：本地规则引擎 + 大模型解读 + 一键确认入佳明课程库。 */
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../../api/client'
import type { DailyProposalConfirmResponse, DailyProposalResponse, TrainingSession } from '../../../api/types'
import { useActionMutation } from '../../../hooks/useActionMutation'
import { formatPrescriptionStep, ZONE_LABELS, zoneLabel } from '../../plan/weekly/format'
import { Chip, type Tone } from '../../ui/badges'
import { Section } from '../../ui/layout'
import { sportLabel } from '../../../lib/sports'

const DECISION_META: Record<string, [string, Tone]> = {
  rest: ['休息', 'p1'], downgrade: ['降级', 'p2'], maintain: ['维持', 'p4'],
  upgrade: ['进阶', 'p3'], makeup: ['进阶补课', 'accent'], upgrade_makeup: ['进阶补课', 'accent'],
  indoor_swap: ['室内替代', 'p2'], weather_swap: ['室内替代', 'p2'],
}
const STATUS_LABEL: Record<string, string> = { pending: '待确认', confirmed: '已确认', kept_original: '已按原计划确认', synced: '已同步课程库' }
const SPORT_CHOICES = [['running', '跑步'], ['strength', '力量'], ['mobility', '柔韧拉伸'], ['indoorCardio', '室内有氧']] as const
const ZONE_CHOICES: ReadonlyArray<[string, string]> = [['', '不限定'], ...Object.entries(ZONE_LABELS)]
const readinessTone = (s?: number | null): Tone => (s == null ? 'neutral' : s >= 75 ? 'p4' : s >= 55 ? 'accent' : s >= 35 ? 'p2' : 'p1')
const FIELD_CLS = 'mt-1 w-full rounded border px-2 py-1 text-[var(--hs-fs-small)]'
const FIELD_STYLE = { borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink)' }

function SessionPreview({ title, session, highlight }: { title: string; session?: TrainingSession | null; highlight?: boolean }) {
  const steps = session ? [...(session.warmup ?? []), ...(session.main ?? []), ...(session.cooldown ?? [])] : []
  return (
    <div className="rounded-[var(--hs-r-sm)] border p-3" style={{ borderColor: highlight ? 'var(--hs-accent)' : 'var(--hs-border)', background: highlight ? 'var(--hs-accent-soft)' : 'var(--hs-surface-2)' }}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[var(--hs-fs-micro)] font-bold" style={{ color: 'var(--hs-ink-3)' }}>{title}</span>
        {session && <Chip tone={highlight ? 'accent' : 'neutral'}>{sportLabel(session.sport)}</Chip>}
      </div>
      {!session ? (
        <p className="mt-2 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>休息 / 无训练课表</p>
      ) : (
        <div className="mt-1.5 space-y-1.5">
          <div className="text-[var(--hs-fs-body)] font-semibold" style={{ color: 'var(--hs-ink)' }}>{session.name}</div>
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
            {session.duration_min ? `时长 ${session.duration_min} min` : '时长按步执行'}
            {session.target_hr_zone ? ` · 目标 ${zoneLabel(session.target_hr_zone)}` : ''}
            {session.distance_m ? ` · ${session.distance_m} m` : ''}
          </div>
          {steps.length > 0 && (
            <ul className="space-y-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
              {steps.map((st, idx) => <li key={idx}>• {formatPrescriptionStep(st, true)}</li>)}
            </ul>
          )}
          {session.strength && session.strength.length > 0 && (
            <ul className="space-y-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
              {session.strength.map((s, idx) => <li key={idx}>• {s.exercise} {s.sets}×{s.reps}{s.load_kg ? ` @${s.load_kg}kg` : ''}（休 {s.rest_sec}s）</li>)}
            </ul>
          )}
          {session.sport === 'strength' && <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>防失眠提示：建议 19:30 前完成 · 组间休息 60–90s</div>}
        </div>
      )}
    </div>
  )
}

function buildEvidenceTags(e?: Record<string, unknown>): string[] {
  if (!e) return []
  const n = (k: string) => (typeof e[k] === 'number' ? (e[k] as number) : null)
  const hrvZ = n('hrv_z_score') ?? n('hrv_z')
  const rhrD = n('rhr_delta_bpm') ?? n('rhr_delta')
  const missed = n('missed_days')
  return [
    n('sleep_hours') != null && `睡眠 ${n('sleep_hours')!.toFixed(1)}h`,
    n('sleep_score') != null && `睡眠分 ${Math.round(n('sleep_score')!)}`,
    hrvZ != null && `HRV 偏离 ${hrvZ >= 0 ? '+' : ''}${hrvZ.toFixed(2)}σ`,
    rhrD != null && `RHR 变化 ${rhrD >= 0 ? '+' : ''}${rhrD.toFixed(1)} bpm`,
    n('acwr') != null && `ACWR ${n('acwr')!.toFixed(2)}`,
    n('tsb') != null && `TSB ${n('tsb')!.toFixed(1)}`,
    missed != null && missed > 0 && `近日缺练 ${missed} 天`,
    (e['is_night_shift_today'] === true || e['night_shift'] === true) && '今日夜班（19:30前完课）',
    (e['is_night_shift_yesterday'] === true || e['next_day_after_night_shift'] === true) && '下夜班次日保护',
    e['weather_force_indoor'] === true && '恶劣天气室内护栏',
    e['strength_forbidden'] === true && '力量防失眠护栏触发',
    e['alcohol_prev'] === true && '昨夜饮酒（Day+1）',
    n('spo2_lowest') != null && `最低血氧 ${Math.round(n('spo2_lowest')!)}%`,
    typeof e['weather'] === 'string' && e['weather'] && `天气 ${e['weather']}`,
  ].filter(Boolean) as string[]
}

export function DailyCoachCard({ day, onConfirmed }: { day: string; onConfirmed?: () => void }) {
  const qc = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [edit, setEdit] = useState({ name: '', sport: 'running', duration: 45, zone: '' })
  const [actionMsg, setActionMsg] = useState<string | null>(null)

  const proposalQ = useQuery<DailyProposalResponse, ApiError>({
    queryKey: ['dailyProposal', day], queryFn: () => api.get(`/api/coach/daily-proposal?date=${day}`), retry: false,
  })
  const proposal = proposalQ.data
  const notFound = proposalQ.error instanceof ApiError && proposalQ.error.status === 404

  useEffect(() => { setEditing(false); setActionMsg(null) }, [day])
  useEffect(() => {
    const base = proposal?.proposed_session ?? proposal?.original_session
    if (base) setEdit({ name: base.name, sport: base.sport, duration: base.duration_min ?? 45, zone: base.target_hr_zone ?? '' })
  }, [proposal?.id, proposal?.proposed_session, proposal?.original_session])

  const generate = useActionMutation<DailyProposalResponse, string>({
    mutationFn: (targetDay) => api.post(`/api/coach/daily-proposal/generate?date=${targetDay}&use_llm=true`, {}),
    setStatus: (m) => setActionMsg(m), successMsg: '已生成最新调课建议（仅建议态，尚未写入佳明课程库）',
    errorPrefix: '生成失败',
    onSuccess: (res, targetDay) => {
      const keyDay = res.date || targetDay
      qc.setQueryData(['dailyProposal', keyDay], res)
      qc.invalidateQueries({ queryKey: ['dailyProposal', keyDay] })
    },
  })

  const confirm = useActionMutation<DailyProposalConfirmResponse, { proposalId: string; targetDay: string; action: 'confirm_proposed' | 'keep_original'; edited_session?: TrainingSession | null }>({
    mutationFn: ({ proposalId, action, edited_session }) =>
      api.post(`/api/coach/daily-proposal/${proposalId}/confirm`, { action, edited_session: edited_session ?? null, sync_garmin: true }),
    setStatus: (m) => setActionMsg(m), errorPrefix: '确认失败',
    onSuccess: (res, vars) => {
      const keyDay = res.proposal?.date || vars.targetDay
      qc.setQueryData(['dailyProposal', keyDay], res.proposal)
      qc.invalidateQueries({ queryKey: ['dailyProposal', keyDay] })
      setEditing(false)
      const g = res.garmin_upload
      setActionMsg(`${g ? `佳明课程库：${g.status}${g.garmin_workout_id ? `（ID ${g.garmin_workout_id}）` : ''}${g.message ? ` · ${g.message}` : ''}` : '已确认本地课表'}（仅入库，不排手表日历、不删旧课程）`)
      onConfirmed?.()
    },
  })

  const buildEditedSession = (): TrainingSession | null => {
    const base = proposal?.proposed_session ?? proposal?.original_session
    return base ? { ...base, name: edit.name.trim() || base.name, sport: edit.sport as TrainingSession['sport'], duration_min: Math.max(15, Math.min(120, Number(edit.duration) || 45)), target_hr_zone: edit.zone || null } : null
  }

  const busy = generate.isPending || confirm.isPending
  const decision = proposal ? (DECISION_META[proposal.decision.toLowerCase()] ?? [proposal.decision, 'neutral' as Tone]) : null
  const evidenceTags = buildEvidenceTags(proposal?.evidence)

  if (notFound && !proposal) {
    return (
      <section id="sec-daily-coach" className="hs-card flex flex-wrap items-center justify-between gap-3 !py-3.5">
        <div className="min-w-[220px]">
          <div className="flex items-center gap-2">
            <h2 className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>今日动态调课建议</h2>
            <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>结合睡眠、HRV、RHR、ACWR 与夜班排班评估今日处方</span>
          </div>
          {actionMsg && <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p1)' }}>{actionMsg}</p>}
        </div>
        <button className="hs-btn hs-btn-primary shrink-0" onClick={() => generate.mutate(day)} disabled={busy}>
          {generate.isPending ? '生成中…' : '生成调课建议'}
        </button>
      </section>
    )
  }

  return (
    <Section
      id="sec-daily-coach"
      title="今日动态调课建议"
      hint="本地规则护栏先校验恢复与负荷，再生成调课建议；确认后仅同步至佳明课程库（不排手表日历）"
      right={<button className="hs-btn" onClick={() => generate.mutate(day)} disabled={busy}>{generate.isPending ? '生成中…' : proposal ? '重新生成建议' : '生成调课建议'}</button>}
    >
      {proposalQ.isLoading && <div className="hs-skeleton h-16" />}
      {proposalQ.error && !notFound && (
        <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>读取调课建议失败：[{(proposalQ.error as ApiError).code}] {(proposalQ.error as ApiError).message}</p>
      )}
      {proposal && decision && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Chip tone={readinessTone(proposal.readiness_score)} solid>Readiness {proposal.readiness_score != null ? Math.round(proposal.readiness_score) : '—'}</Chip>
            <Chip tone={decision[1]}>{decision[0]}</Chip>
            <Chip tone={proposal.status === 'synced' || proposal.status === 'confirmed' ? 'p4' : 'neutral'}>{STATUS_LABEL[proposal.status] ?? proposal.status}</Chip>
            <Chip tone="neutral">{proposal.source === 'llm' ? '大模型辅助' : '本地规则兜底'}</Chip>
            {proposal.garmin_workout_id && <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>课程库 ID #{proposal.garmin_workout_id}</span>}
          </div>

          {evidenceTags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {evidenceTags.map((tag) => (
                <span key={tag} className="rounded border px-2 py-0.5 text-[var(--hs-fs-micro)]" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface-2)', color: 'var(--hs-ink-2)' }}>{tag}</span>
              ))}
            </div>
          )}

          <div className="grid gap-3 md:grid-cols-2">
            <SessionPreview title="原计划课表" session={proposal.original_session} />
            <SessionPreview title="今日建议课表" session={proposal.proposed_session} highlight={proposal.decision.toUpperCase() !== 'MAINTAIN'} />
          </div>

          {proposal.coach_rationale && (
            <p className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-small)] leading-relaxed" style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink-2)' }}>
              <span className="font-bold" style={{ color: 'var(--hs-ink)' }}>教练解读：</span>{proposal.coach_rationale}
            </p>
          )}

          {editing && (proposal.proposed_session || proposal.original_session) && (
            <div className="grid gap-2 rounded-[var(--hs-r-sm)] border p-3 sm:grid-cols-4" style={{ borderColor: 'var(--hs-accent)', background: 'var(--hs-surface-2)' }}>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                课程名称<input className={FIELD_CLS} style={FIELD_STYLE} value={edit.name} onChange={(e) => setEdit((v) => ({ ...v, name: e.target.value }))} />
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                运动类型
                <select className={FIELD_CLS} style={FIELD_STYLE} value={edit.sport} onChange={(e) => setEdit((v) => ({ ...v, sport: e.target.value }))}>
                  {SPORT_CHOICES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                时长（min）<input type="number" min={15} max={120} className={FIELD_CLS} style={FIELD_STYLE} value={edit.duration} onChange={(e) => setEdit((v) => ({ ...v, duration: Number(e.target.value) }))} />
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                目标心率区
                <select className={FIELD_CLS} style={FIELD_STYLE} value={edit.zone} onChange={(e) => setEdit((v) => ({ ...v, zone: e.target.value }))}>
                  {ZONE_CHOICES.map(([v, l]) => <option key={v || 'none'} value={v}>{l}</option>)}
                </select>
              </label>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button
              className="hs-btn hs-btn-primary"
              disabled={busy}
              onClick={() => confirm.mutate(editing ? { proposalId: proposal.id, targetDay: day, action: 'confirm_proposed', edited_session: buildEditedSession() } : { proposalId: proposal.id, targetDay: day, action: 'confirm_proposed' })}
            >
              {confirm.isPending ? '同步中…' : editing ? '保存微调并同步课程库' : '一键确认并同步佳明课程库'}
            </button>
            {proposal.original_session && proposal.decision.toUpperCase() !== 'MAINTAIN' && (
              <button className="hs-btn" disabled={busy} onClick={() => confirm.mutate({ proposalId: proposal.id, targetDay: day, action: 'keep_original' })}>按原计划同步课程库</button>
            )}
            {(proposal.proposed_session || proposal.original_session) && (
              <button className="hs-btn" disabled={busy} onClick={() => setEditing((v) => !v)}>{editing ? '取消微调' : '手动微调'}</button>
            )}
            <span className="ml-auto text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>仅写入佳明课程库，不排手表日历、不删旧课程</span>
          </div>

          {actionMsg && <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-2)' }}>{actionMsg}</p>}
        </div>
      )}
    </Section>
  )
}
