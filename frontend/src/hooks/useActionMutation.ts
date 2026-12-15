import { useMutation, useQueryClient, type QueryKey } from '@tanstack/react-query'
import type { ApiError } from '../api/client'

export interface ActionMutationOptions<TData, TVars> {
  mutationFn: (vars: TVars) => Promise<TData>
  invalidate?: QueryKey[] | ((data: TData, vars: TVars) => QueryKey[])
  onSuccess?: (data: TData, vars: TVars) => void
  onError?: (err: ApiError, vars: TVars) => void
  onSettled?: () => void
  setStatus?: (msg: string, isError?: boolean) => void
  successMsg?: string | ((data: TData, vars: TVars) => string | undefined)
  errorPrefix?: string
}

/** 统一变更 hook：收敛成功提示、错误格式化与多缓存失效样板。 */
export function useActionMutation<TData = unknown, TVars = void>(
  opts: ActionMutationOptions<TData, TVars>,
) {
  const qc = useQueryClient()
  return useMutation<TData, ApiError, TVars>({
    mutationFn: opts.mutationFn,
    onSuccess: (data, vars) => {
      const msg = typeof opts.successMsg === 'function' ? opts.successMsg(data, vars) : opts.successMsg
      if (msg && opts.setStatus) opts.setStatus(msg, false)
      const keys = typeof opts.invalidate === 'function' ? opts.invalidate(data, vars) : opts.invalidate
      keys?.forEach((queryKey) => void qc.invalidateQueries({ queryKey }))
      opts.onSuccess?.(data, vars)
    },
    onError: (err, vars) => {
      if (opts.setStatus) {
        const detail = err.code ? `[${err.code}] ${err.message}` : err.message
        opts.setStatus(`${opts.errorPrefix ?? '操作失败'}：${detail}`, true)
      }
      opts.onError?.(err, vars)
    },
    onSettled: () => opts.onSettled?.(),
  })
}
