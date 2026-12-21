/** 统一 API 客户端：解析后端标准错误结构并透传 X-Request-ID。 */
export const REQUEST_ID_HEADER = 'X-Request-ID'

function newRequestId(): string {
  const c = globalThis.crypto
  if (c?.randomUUID) return c.randomUUID()
  if (c?.getRandomValues) {
    const buf = new Uint8Array(16)
    c.getRandomValues(buf)
    return Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('')
  }
  return Math.random().toString(16).slice(2) + Date.now().toString(16)
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public detail: Record<string, unknown>,
    public requestId: string | null = null,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const requestId = newRequestId()
  const res = await fetch(path, {
    ...init,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json', [REQUEST_ID_HEADER]: requestId, ...(init?.headers ?? {}) },
  })
  const echoed = res.headers.get(REQUEST_ID_HEADER) ?? requestId
  if (!res.ok) {
    let code = 'E_UNKNOWN', message = res.statusText || `HTTP ${res.status}`, detail: Record<string, unknown> = {}
    try {
      const body = await res.json()
      if (body?.error) {
        code = body.error.code ?? code
        message = body.error.message ?? message
        detail = body.error.detail ?? {}
      } else if (body?.guardrail_code) {
        code = String(body.guardrail_code)
        message = String(body.message ?? message)
        detail = {
          guardrail_code: body.guardrail_code,
          severity: body.severity ?? null,
          safe_fallback: body.safe_fallback ?? null,
        }
      } else if (Array.isArray(body?.detail)) {
        code = 'E_VALIDATION'
        const msgs = body.detail
          .map((item: { loc?: unknown[]; msg?: string }) => {
            const loc = Array.isArray(item?.loc) ? item.loc.slice(1).join('.') : ''
            return loc ? `${loc}: ${item?.msg ?? ''}` : String(item?.msg ?? '')
          })
          .filter(Boolean)
        message = msgs.join('；') || '参数校验失败'
        detail = { errors: body.detail }
      } else if (typeof body?.detail === 'string') {
        message = body.detail
      } else if (typeof body?.reason === 'string') {
        message = body.reason
      }
    } catch { /* 非 JSON 响应 */ }
    throw new ApiError(res.status, code, message, detail, echoed)
  }
  return (await res.json()) as T
}

const send = (method: string) => <T>(path: string, body?: unknown, idempotencyKey?: string) =>
  request<T>(path, {
    method,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: send('POST'),
  put: send('PUT'),
  del: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: 'DELETE', body: body !== undefined ? JSON.stringify(body) : undefined }),
}
