import { useEffect, type CSSProperties, type ReactNode } from 'react'

/** 监听 Esc 关闭弹层 / 抽屉 / 浮层。 */
export function useEscapeClose(active: boolean, onClose: () => void) {
  useEffect(() => {
    if (!active) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, onClose])
}

/** 共用弹层遮罩容器：遮罩点击 / Esc 关闭，内容区阻止冒泡。 */
export function DialogBackdrop({
  onClose,
  label,
  className = 'fixed inset-0 z-50 flex items-center justify-center p-4',
  style = { background: 'rgba(16,21,28,0.45)' },
  panelClassName,
  panelStyle,
  children,
}: {
  onClose: () => void
  label?: string
  className?: string
  style?: CSSProperties
  panelClassName: string
  panelStyle?: CSSProperties
  children: ReactNode
}) {
  useEscapeClose(true, onClose)
  return (
    <div
      className={className}
      style={style}
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={label}
    >
      <div className={panelClassName} style={panelStyle} onClick={(e) => e.stopPropagation()}>
        {children}
      </div>
    </div>
  )
}

const MAX_W = { md: 'max-w-md', xl: 'max-w-xl', '3xl': 'max-w-3xl' } as const

/** 轻量弹层：遮罩点击 / Esc 关闭；内容区阻止冒泡。 */
export function Modal({
  title,
  subtitle,
  onClose,
  children,
  size = '3xl',
  hideClose,
  backdropStyle,
}: {
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
  size?: keyof typeof MAX_W
  hideClose?: boolean
  backdropStyle?: CSSProperties
}) {
  return (
    <DialogBackdrop
      onClose={onClose}
      label={title}
      className="fixed inset-0 z-50 flex items-start justify-center overflow-auto p-4 sm:p-8"
      style={backdropStyle ?? { background: 'rgba(16,21,28,0.45)' }}
      panelClassName={`hs-card my-auto max-h-[88vh] w-full overflow-y-auto ${MAX_W[size]}`}
    >
      <div className="mb-3 flex items-start justify-between gap-3">
        <div>
          <h2 className="text-[var(--hs-fs-h3)] font-semibold hs-text-1">{title}</h2>
          {subtitle && (
            <p className="text-[var(--hs-fs-micro)]" style={{ color: 'var(--hs-ink-4)' }}>
              {subtitle}
            </p>
          )}
        </div>
        {!hideClose && (
          <button type="button" onClick={onClose} className="hs-btn shrink-0">
            关闭
          </button>
        )}
      </div>
      {children}
    </DialogBackdrop>
  )
}

/** 二次确认弹窗：复用 Modal（自动支持 Esc 与遮罩关闭）。 */
export function ConfirmDialog({
  title,
  body,
  confirmText,
  busy = false,
  onCancel,
  onConfirm,
}: {
  title: string
  body: string
  confirmText: string
  busy?: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <Modal title={title} size="md" hideClose onClose={() => !busy && onCancel()}>
      <p className="text-[var(--hs-fs-small)] leading-relaxed" style={{ color: 'var(--hs-ink-2)' }}>
        {body}
      </p>
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" className="hs-btn" onClick={onCancel} disabled={busy}>
          取消
        </button>
        <button type="button" className="hs-btn hs-btn-primary" onClick={onConfirm} disabled={busy}>
          {busy ? '处理中…' : confirmText}
        </button>
      </div>
    </Modal>
  )
}
