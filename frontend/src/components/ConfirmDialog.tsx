import { useEffect, useId, useRef, type ReactNode } from 'react'

/** 確認ダイアログに出す内容。確定のボタンには操作名（「削除する」など）を書く */
export type ConfirmOptions = {
  readonly title: string
  readonly message: ReactNode
  readonly confirmLabel: string
  /** 取り消せない操作（削除など）は確定のボタンを危険の色にする */
  readonly danger?: boolean
}

/** 確認ダイアログ。開くと閉じるは hooks/useConfirmDialog.tsx の useConfirmDialog が受け持つ */
export function ConfirmDialog({
  title,
  message,
  confirmLabel,
  danger = false,
  onResult,
}: ConfirmOptions & { readonly onResult: (ok: boolean) => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const resultRef = useRef(false)
  const titleId = useId()
  const messageId = useId()

  useEffect(() => {
    const el = dialogRef.current
    if (el && !el.open) el.showModal()
    // 誤って確定しないよう、最初のフォーカスはキャンセルに置く
    cancelRef.current?.focus()
  }, [])

  const close = (ok: boolean) => {
    resultRef.current = ok
    const el = dialogRef.current
    if (el?.open) el.close()
    else onResult(ok)
  }

  return (
    <dialog
      ref={dialogRef}
      className="dialog confirm-dialog"
      role="alertdialog"
      aria-labelledby={titleId}
      aria-describedby={messageId}
      onClose={() => onResult(resultRef.current)}
    >
      <div className="dialog__header">
        <h2 id={titleId} className="dialog__title">
          {title}
        </h2>
      </div>
      <div id={messageId} className="dialog__body confirm-dialog__body">
        {message}
      </div>
      <div className="dialog__footer">
        <button ref={cancelRef} type="button" className="btn btn--gray" onClick={() => close(false)}>
          キャンセル
        </button>
        <button type="button" className={danger ? 'btn btn--danger' : 'btn btn--filled'} onClick={() => close(true)}>
          {confirmLabel}
        </button>
      </div>
    </dialog>
  )
}
