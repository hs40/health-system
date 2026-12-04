/**
 * 今日动态调课建议卡片：本地规则引擎 + 大模型解读 + 一键确认入佳明课程库。
 *
 * 交互闭环：
 * - 不直接静默覆盖手表课表，先展示客观数据依据与原/拟课表对比；
 * - 支持一键确认同步、按原计划同步、轻量客观参数微调（名称/类型/时长/心率区）、重新生成；
 * - 严格不包含任何主观状态反馈表单；同步仅放入佳明课程库（不排日历、不删除旧课程）。
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../../api/client'
import type {
  DailyProposalConfirmResponse,
  DailyProposalResponse,
  TrainingSession,
} from '../../../api/types'
import { Chip } from '../../ui/badges'
import { Section } from '../../ui/layout'
import { sportLabel } from '../../../lib/sports'

const DECISION_META: Record<
  string,
  { label: string; tone: 'p1' | 'p2' | 'p3' | 'p4' | 'accent' | 'neutral' }
> = {
  rest: { label: '休息', tone: 'p1' },
  REST: { label: '休息', tone: 'p1' },
  downgrade: { label: '降级', tone: 'p2' },
  DOWNGRADE: { label: '降级', tone: 'p2' },
  maintain: { label: '维持', tone: 'p4' },
  MAINTAIN: { label: '维持', tone: 'p4' },
  upgrade: { label: '进阶', tone: 'p3' },
  makeup: { label: '进阶补课', tone: 'accent' },
  UPGRADE_MAKEUP: { label: '进阶补课', tone: 'accent' },
  indoor_swap: { label: '室内替代', tone: 'p2' },
  WEATHER_SWAP: { label: '室内替代', tone: 'p2' },
}

const STATUS_LABEL: Record<string, string> = {
  pending: '待确认',
  confirmed: '已确认',
  kept_original: '已按原计划确认',
  synced: '已同步课程库',
}

const SPORT_CHOICES = [
  { value: 'running', label: '跑步' },
  { value: 'strength', label: '力量' },
  { value: 'mobility', label: '柔韧拉伸' },
  { value: 'indoorCardio', label: '室内有氧' },
] as const

const ZONE_LABELS: Record<string, string> = {
  Z1: '热身恢复',
  Z2: '轻松有氧',
  Z3: '有氧节奏',
  Z4: '阈值强度',
  Z5: '极限强度',
}

function zoneLabel(z?: string | number | null): string {
  if (z == null || z === '') return ''
  const key = typeof z === 'number' ? `Z${z}` : String(z).toUpperCase()
  return ZONE_LABELS[key] ?? key
}

const ZONE_CHOICES = [
  { value: '', label: '不限定' },
  { value: 'Z1', label: '热身恢复' },
  { value: 'Z2', label: '轻松有氧' },
  { value: 'Z3', label: '有氧节奏' },
  { value: 'Z4', label: '阈值强度' },
  { value: 'Z5', label: '极限强度' },
] as const

function readinessTone(score?: number | null): 'p1' | 'p2' | 'accent' | 'p4' | 'neutral' {
  if (score == null) return 'neutral'
  if (score >= 75) return 'p4'
  if (score >= 55) return 'accent'
  if (score >= 35) return 'p2'
  return 'p1'
}

function formatStep(st: Record<string, unknown>): string {
  if (st['repeat'] && Array.isArray(st['steps'])) {
    const sub = (st['steps'] as Record<string, unknown>[]).map(formatStep).join(' / ')
    return `重复 ${st['repeat']} 组：${sub}`
  }
  const parts: string[] = []
  if (st['name']) parts.push(String(st['name']))
  if (st['duration_sec']) parts.push(`${Math.round(Number(st['duration_sec']) / 60)} min`)
  if (st['distance_m']) parts.push(`${st['distance_m']} m`)
  if (st['hr_low'] && st['hr_high']) {
    parts.push(`${st['hr_low']}–${st['hr_high']} bpm`)
  } else if (st['hr_zone']) {
    parts.push(zoneLabel(st['hr_zone'] as number))
  }
  return parts.join(' · ') || '—'
}

function SessionPreview({
  title,
  session,
  highlight,
}: {
  title: string
  session?: TrainingSession | null
  highlight?: boolean
}) {
  return (
    <div
      className="rounded-[var(--hs-r-sm)] border p-3"
      style={{
        borderColor: highlight ? 'var(--hs-accent)' : 'var(--hs-border)',
        background: highlight ? 'var(--hs-accent-soft)' : 'var(--hs-surface-2)',
      }}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[var(--hs-fs-micro)] font-bold" style={{ color: 'var(--hs-ink-3)' }}>
          {title}
        </span>
        {session && (
          <Chip tone={highlight ? 'accent' : 'neutral'}>{sportLabel(session.sport)}</Chip>
        )}
      </div>

      {!session ? (
        <p className="mt-2 text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-4)' }}>
          休息 / 无训练课表
        </p>
      ) : (
        <div className="mt-1.5 space-y-1.5">
          <div className="text-[var(--hs-fs-body)] font-semibold" style={{ color: 'var(--hs-ink)' }}>
            {session.name}
          </div>
          <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
            {session.duration_min ? `时长 ${session.duration_min} min` : '时长按步执行'}
            {session.target_hr_zone ? ` · 目标 ${zoneLabel(session.target_hr_zone)}` : ''}
            {session.distance_m ? ` · ${session.distance_m} m` : ''}
          </div>
          {[...(session.warmup ?? []), ...(session.main ?? []), ...(session.cooldown ?? [])].length >
            0 && (
            <ul className="space-y-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
              {[...(session.warmup ?? []), ...(session.main ?? []), ...(session.cooldown ?? [])].map(
                (st, idx) => (
                  <li key={idx}>• {formatStep(st)}</li>
                ),
              )}
            </ul>
          )}
          {session.strength && session.strength.length > 0 && (
            <ul className="space-y-0.5 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-2)' }}>
              {session.strength.map((s, idx) => (
                <li key={idx}>
                  • {s.exercise} {s.sets}×{s.reps}
                  {s.load_kg ? ` @${s.load_kg}kg` : ''}（休 {s.rest_sec}s）
                </li>
              ))}
            </ul>
          )}
          {session.sport === 'strength' && (
            <div className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p2)' }}>
              防失眠提示：建议 19:30 前完成 · 组间休息 60–90s
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function buildEvidenceTags(evidence?: Record<string, unknown>): string[] {
  if (!evidence) return []
  const tags: string[] = []
  const num = (k: string) => (typeof evidence[k] === 'number' ? (evidence[k] as number) : null)

  const sleepH = num('sleep_hours')
  if (sleepH != null) tags.push(`睡眠 ${sleepH.toFixed(1)}h`)
  const sleepS = num('sleep_score')
  if (sleepS != null) tags.push(`睡眠分 ${Math.round(sleepS)}`)
  const hrvZ = num('hrv_z_score') ?? num('hrv_z')
  if (hrvZ != null) tags.push(`HRV 偏离 ${hrvZ >= 0 ? '+' : ''}${hrvZ.toFixed(2)}σ`)
  const rhrD = num('rhr_delta_bpm') ?? num('rhr_delta')
  if (rhrD != null) tags.push(`RHR 变化 ${rhrD >= 0 ? '+' : ''}${rhrD.toFixed(1)} bpm`)
  const acwr = num('acwr')
  if (acwr != null) tags.push(`ACWR ${acwr.toFixed(2)}`)
  const tsb = num('tsb')
  if (tsb != null) tags.push(`TSB ${tsb.toFixed(1)}`)
  const missed = num('missed_days')
  if (missed != null && missed > 0) tags.push(`近日缺练 ${missed} 天`)
  if (evidence['is_night_shift_today'] === true || evidence['night_shift'] === true) {
    tags.push('今日夜班（19:30前完课）')
  }
  if (evidence['is_night_shift_yesterday'] === true || evidence['next_day_after_night_shift'] === true) {
    tags.push('下夜班次日保护')
  }
  if (evidence['weather_force_indoor'] === true) tags.push('恶劣天气室内护栏')
  if (evidence['strength_forbidden'] === true) tags.push('力量防失眠护栏触发')
  if (evidence['alcohol_prev'] === true) tags.push('昨夜饮酒（Day+1）')
  const estMg = num('estazolam_prev_mg')
  if (estMg != null && estMg > 0) tags.push(`艾司唑仑 ${estMg}mg`)
  const spo2Low = num('spo2_lowest')
  if (spo2Low != null) tags.push(`最低血氧 ${Math.round(spo2Low)}%`)
  const weather = evidence['weather']
  if (typeof weather === 'string' && weather) tags.push(`天气 ${weather}`)

  return tags
}

export function DailyCoachCard({
  day,
  onConfirmed,
}: {
  day: string
  onConfirmed?: () => void
}) {
  const qc = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [editName, setEditName] = useState('')
  const [editSport, setEditSport] = useState<string>('running')
  const [editDuration, setEditDuration] = useState<number>(45)
  const [editZone, setEditZone] = useState<string>('')
  const [actionMsg, setActionMsg] = useState<string | null>(null)

  const proposalQ = useQuery<DailyProposalResponse, ApiError>({
    queryKey: ['dailyProposal', day],
    queryFn: () => api.get<DailyProposalResponse>(`/api/coach/daily-proposal?date=${day}`),
    retry: false,
  })

  const proposal = proposalQ.data
  const notFound = proposalQ.error instanceof ApiError && proposalQ.error.status === 404

  useEffect(() => {
    setEditing(false)
    setActionMsg(null)
  }, [day])

  useEffect(() => {
    const base = proposal?.proposed_session ?? proposal?.original_session
    if (base) {
      setEditName(base.name)
      setEditSport(base.sport)
      setEditDuration(base.duration_min ?? 45)
      setEditZone(base.target_hr_zone ?? '')
    }
  }, [proposal?.id, proposal?.proposed_session, proposal?.original_session])

  const generate = useMutation<DailyProposalResponse, ApiError>({
    mutationFn: () =>
      api.post<DailyProposalResponse>(`/api/coach/daily-proposal/generate?date=${day}&use_llm=true`, {}),
    onSuccess: (res) => {
      qc.setQueryData(['dailyProposal', day], res)
      setActionMsg('已生成最新调课建议（仅建议态，尚未写入佳明课程库）')
      void qc.invalidateQueries({ queryKey: ['dailyProposal', day] })
    },
    onError: (e) => setActionMsg(`生成失败：[${e.code}] ${e.message}`),
  })

  const confirm = useMutation<
    DailyProposalConfirmResponse,
    ApiError,
    { action: 'confirm_proposed' | 'keep_original'; edited_session?: TrainingSession | null }
  >({
    mutationFn: ({ action, edited_session }) => {
      if (!proposal) throw new Error('暂无可确认的建议')
      return api.post<DailyProposalConfirmResponse>(`/api/coach/daily-proposal/${proposal.id}/confirm`, {
        action,
        edited_session: edited_session ?? null,
        sync_garmin: true,
      })
    },
    onSuccess: (res) => {
      qc.setQueryData(['dailyProposal', day], res.proposal)
      setEditing(false)
      const g = res.garmin_upload
      const gText = g
        ? `佳明课程库：${g.status}${g.garmin_workout_id ? `（ID ${g.garmin_workout_id}）` : ''}${g.message ? ` · ${g.message}` : ''}`
        : '已确认本地课表'
      setActionMsg(`${gText}（仅入库，不排手表日历、不删旧课程）`)
      void qc.invalidateQueries({ queryKey: ['dailyProposal', day] })
      onConfirmed?.()
    },
    onError: (e) => setActionMsg(`确认失败：[${e.code}] ${e.message}`),
  })

  const buildEditedSession = (): TrainingSession | null => {
    const base = proposal?.proposed_session ?? proposal?.original_session
    if (!base) return null
    return {
      ...base,
      name: editName.trim() || base.name,
      sport: editSport as TrainingSession['sport'],
      duration_min: Math.max(15, Math.min(120, Number(editDuration) || 45)),
      target_hr_zone: editZone || null,
    }
  }

  const busy = generate.isPending || confirm.isPending
  const decisionMeta = proposal
    ? (DECISION_META[proposal.decision] ?? { label: proposal.decision, tone: 'neutral' as const })
    : null
  const evidenceTags = buildEvidenceTags(proposal?.evidence)

  if (notFound && !proposal) {
    return (
      <section
        id="sec-daily-coach"
        className="hs-card flex flex-wrap items-center justify-between gap-3 !py-3.5"
      >
        <div className="min-w-[220px]">
          <div className="flex items-center gap-2">
            <h2 className="text-[var(--hs-fs-h3)] font-bold" style={{ color: 'var(--hs-ink)' }}>
              今日动态调课建议
            </h2>
            <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              结合睡眠、HRV、RHR、ACWR 与夜班排班评估今日处方
            </span>
          </div>
          {actionMsg && (
            <p className="mt-1 text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-p1)' }}>
              {actionMsg}
            </p>
          )}
        </div>
        <button
          className="hs-btn hs-btn-primary shrink-0"
          onClick={() => generate.mutate()}
          disabled={busy}
        >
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
      right={
        <button
          className="hs-btn"
          onClick={() => generate.mutate()}
          disabled={busy}
        >
          {generate.isPending ? '生成中…' : proposal ? '重新生成建议' : '生成调课建议'}
        </button>
      }
    >
      {proposalQ.isLoading && <div className="hs-skeleton h-16" />}

      {proposalQ.error && !notFound && (
        <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-p1)' }}>
          读取调课建议失败：[{(proposalQ.error as ApiError).code}] {(proposalQ.error as ApiError).message}
        </p>
      )}

      {proposal && decisionMeta && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Chip tone={readinessTone(proposal.readiness_score)} solid>
              Readiness {proposal.readiness_score != null ? Math.round(proposal.readiness_score) : '—'}
            </Chip>
            <Chip tone={decisionMeta.tone}>{decisionMeta.label}</Chip>
            <Chip tone={proposal.status === 'synced' || proposal.status === 'confirmed' ? 'p4' : 'neutral'}>
              {STATUS_LABEL[proposal.status] ?? proposal.status}
            </Chip>
            <Chip tone="neutral">{proposal.source === 'llm' ? '大模型辅助' : '本地规则兜底'}</Chip>
            {proposal.garmin_workout_id && (
              <span className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
                课程库 ID #{proposal.garmin_workout_id}
              </span>
            )}
          </div>

          {evidenceTags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {evidenceTags.map((tag) => (
                <span
                  key={tag}
                  className="rounded border px-2 py-0.5 text-[var(--hs-fs-micro)]"
                  style={{
                    borderColor: 'var(--hs-border)',
                    background: 'var(--hs-surface-2)',
                    color: 'var(--hs-ink-2)',
                  }}
                >
                  {tag}
                </span>
              ))}
            </div>
          )}

          <div className="grid gap-3 md:grid-cols-2">
            <SessionPreview title="原计划课表" session={proposal.original_session} />
            <SessionPreview
              title="今日建议课表"
              session={proposal.proposed_session}
              highlight={proposal.decision.toUpperCase() !== 'MAINTAIN'}
            />
          </div>

          {proposal.coach_rationale && (
            <p
              className="rounded-[var(--hs-r-sm)] border px-3 py-2 text-[var(--hs-fs-small)] leading-relaxed"
              style={{
                borderColor: 'var(--hs-border)',
                background: 'var(--hs-surface)',
                color: 'var(--hs-ink-2)',
              }}
            >
              <span className="font-bold" style={{ color: 'var(--hs-ink)' }}>
                教练解读：
              </span>
              {proposal.coach_rationale}
            </p>
          )}

          {editing && (proposal.proposed_session || proposal.original_session) && (
            <div
              className="grid gap-2 rounded-[var(--hs-r-sm)] border p-3 sm:grid-cols-4"
              style={{ borderColor: 'var(--hs-accent)', background: 'var(--hs-surface-2)' }}
            >
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                课程名称
                <input
                  className="mt-1 w-full rounded border px-2 py-1 text-[var(--hs-fs-small)]"
                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink)' }}
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                />
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                运动类型
                <select
                  className="mt-1 w-full rounded border px-2 py-1 text-[var(--hs-fs-small)]"
                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink)' }}
                  value={editSport}
                  onChange={(e) => setEditSport(e.target.value)}
                >
                  {SPORT_CHOICES.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                时长（min）
                <input
                  type="number"
                  min={15}
                  max={120}
                  className="mt-1 w-full rounded border px-2 py-1 text-[var(--hs-fs-small)]"
                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink)' }}
                  value={editDuration}
                  onChange={(e) => setEditDuration(Number(e.target.value))}
                />
              </label>
              <label className="block text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-3)' }}>
                目标心率区
                <select
                  className="mt-1 w-full rounded border px-2 py-1 text-[var(--hs-fs-small)]"
                  style={{ borderColor: 'var(--hs-border)', background: 'var(--hs-surface)', color: 'var(--hs-ink)' }}
                  value={editZone}
                  onChange={(e) => setEditZone(e.target.value)}
                >
                  {ZONE_CHOICES.map((z) => (
                    <option key={z.value || 'none'} value={z.value}>
                      {z.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            {editing ? (
              <button
                className="hs-btn hs-btn-primary"
                disabled={busy}
                onClick={() =>
                  confirm.mutate({
                    action: 'confirm_proposed',
                    edited_session: buildEditedSession(),
                  })
                }
              >
                {confirm.isPending ? '同步中…' : '保存微调并同步课程库'}
              </button>
            ) : (
              <button
                className="hs-btn hs-btn-primary"
                disabled={busy}
                onClick={() => confirm.mutate({ action: 'confirm_proposed' })}
              >
                {confirm.isPending ? '同步中…' : '一键确认并同步佳明课程库'}
              </button>
            )}

            {proposal.original_session && proposal.decision.toUpperCase() !== 'MAINTAIN' && (
              <button
                className="hs-btn"
                disabled={busy}
                onClick={() => confirm.mutate({ action: 'keep_original' })}
              >
                按原计划同步课程库
              </button>
            )}

            {(proposal.proposed_session || proposal.original_session) && (
              <button
                className="hs-btn"
                disabled={busy}
                onClick={() => setEditing((v) => !v)}
              >
                {editing ? '取消微调' : '手动微调'}
              </button>
            )}

            <span className="ml-auto text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              仅写入佳明课程库，不排手表日历、不删旧课程
            </span>
          </div>

          {actionMsg && (
            <p className="text-[var(--hs-fs-small)]" style={{ color: 'var(--hs-ink-2)' }}>
              {actionMsg}
            </p>
          )}
        </div>
      )}
    </Section>
  )
}
