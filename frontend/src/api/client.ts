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
      }
    } catch { /* 非 JSON 响应 */ }
    throw new ApiError(res.status, code, message, detail, echoed)
  }
  return (await res.json()) as T
}

const send = (method: string) => <T>(path: string, body?: unknown, idempotencyKey?: string) =>
  request<T>(path, {
    method,
    body: body ? JSON.stringify(body) : undefined,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: send('POST'),
  put: send('PUT'),
  del: <T>(path: string, body?: unknown) => request<T>(path, { method: 'DELETE', body: body ? JSON.stringify(body) : undefined }),
}
