import { useCallback, useId, useState } from 'react'
import { flushSync } from 'react-dom'

export type FieldErrors<F extends string> = Partial<Record<F, string>>

/**
 * フォームの欄ごとの理由（Issue #511）。設計文書 1.5 の「エラー状態」に合わせ、
 * 理由は欄の直下に `.field-error` で出し、欄に `aria-invalid` と理由を指す `aria-describedby` を付ける。
 *
 * - フォームには `noValidate` を付け、ブラウザ標準の吹き出し（英語になることがある）は使わない。
 * - `show` は理由を DOM に反映してから最初の誤った欄にフォーカスし、読み上げに理由を含める。
 * - 入力中に決まる理由（確認欄の不一致など）は、`message` を渡して出す。
 *   `message` は既定引数なので、`undefined` を渡すと保存済みの理由が出る（「出さない」は指定できない）。
 *
 * `fields` は画面に並ぶ順にする（最初の誤った欄を選ぶのに使う）。
 */
export function useFieldErrors<F extends string>(fields: readonly F[]) {
  const [errors, setErrors] = useState<FieldErrors<F>>({})
  const prefix = useId()
  const fieldId = useCallback((field: F) => `${prefix}-${field}`, [prefix])

  /** 欄の id と、理由があるときの aria-invalid・aria-describedby */
  const fieldProps = (field: F, message: string | undefined = errors[field]) => ({
    id: fieldId(field),
    'aria-invalid': message ? ('true' as const) : undefined,
    'aria-describedby': message ? `${fieldId(field)}-error` : undefined,
  })

  /** 欄の直下に置く理由（理由が無ければ何も出さない） */
  const fieldError = (field: F, message: string | undefined = errors[field]) =>
    message ? (
      <p id={`${fieldId(field)}-error`} className="field-error">
        {message}
      </p>
    ) : null

  /** 入力を直した欄の理由を消す */
  const clear = useCallback((field: F) => {
    setErrors((current) => {
      if (!(field in current)) return current
      const next = { ...current }
      delete next[field]
      return next
    })
  }, [])

  /** 理由を出し、最初の誤った欄にフォーカスする（`focus: false` なら移さない）。理由が無ければ false */
  const show = (next: FieldErrors<F>, { focus = true }: { focus?: boolean } = {}) => {
    flushSync(() => setErrors(next))
    const first = fields.find((field) => next[field])
    if (first && focus) document.getElementById(fieldId(first))?.focus()
    return first !== undefined
  }

  const reset = useCallback(() => setErrors({}), [])

  return { errors, fieldId, fieldProps, fieldError, clear, show, reset }
}
