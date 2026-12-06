import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog, type ConfirmOptions } from '../components/ConfirmDialog'

type Pending = { readonly id: number; readonly options: ConfirmOptions; readonly resolve: (ok: boolean) => void }

/**
 * ブラウザ標準の `confirm()` の代わりに、アプリのダイアログ（dialog.css）で確かめる。
 * `confirm` は確定で true、キャンセル・Esc・閉じるで false を返す。返した `dialog` を描画に置く。
 *
 * `active` にはパネルが表示中かを渡す。タブを移ってもパネルは消さずに隠すだけなので（App.tsx）、
 * 隠れたら待っている確認を取りやめにして、見ていない画面の操作を確定させない。
 */
export function useConfirmDialog(active = true) {
  const [pending, setPending] = useState<Pending | null>(null)
  const pendingRef = useRef<Pending | null>(null)
  const nextIdRef = useRef(0)

  // 置き換えた古いダイアログの結果が後から届いても、新しい確認を閉じない
  const settle = useCallback((id: number, ok: boolean) => {
    const current = pendingRef.current
    if (!current || current.id !== id) return
    pendingRef.current = null
    setPending(null)
    current.resolve(ok)
  }, [])

  const confirm = useCallback(
    (options: ConfirmOptions) =>
      new Promise<boolean>((resolve) => {
        // 開いている確認があれば、取りやめとして閉じてから新しい確認を開く
        pendingRef.current?.resolve(false)
        nextIdRef.current += 1
        const next = { id: nextIdRef.current, options, resolve }
        pendingRef.current = next
        setPending(next)
      }),
    [],
  )

  // 画面を離れたら、待っている呼び出し元に取りやめを返す
  useEffect(() => () => pendingRef.current?.resolve(false), [])

  useEffect(() => {
    const current = pendingRef.current
    if (!active && current) settle(current.id, false)
  }, [active, settle])

  const dialog = pending ? (
    <ConfirmDialog key={pending.id} {...pending.options} onResult={(ok) => settle(pending.id, ok)} />
  ) : null
  return { confirm, dialog }
}
