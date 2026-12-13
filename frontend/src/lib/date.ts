/** 本地日期与时长格式化工具（避免 UTC 偏移导致跨日错位）。 */

export function fmtDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function parseISO(iso: string): Date {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, (m ?? 1) - 1, d ?? 1)
}

export const todayISO = (): string => fmtDate(new Date())

export function addDays(iso: string, n: number): string {
  const d = parseISO(iso)
  d.setDate(d.getDate() + n)
  return fmtDate(d)
}

/** 返回 iso 所在周的周一（周一为一周之始，D17）。 */
export function mondayOf(iso: string): string {
  const d = parseISO(iso)
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7))
  return fmtDate(d)
}

/** 秒 → `H:MM:SS` / `MM:SS`（无效值返回 fallback）。 */
export function fmtDurationClock(sec?: number | null, fallback = '—'): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return fallback
  const s = Math.round(sec)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  const mm = String(m).padStart(2, '0')
  const ss = String(r).padStart(2, '0')
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}

export const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
