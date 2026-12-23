import { useId } from 'react'
import type { FieldErrors } from '../../hooks/useFieldErrors'
import { DURATION_FIELDS, DURATION_LABELS, type DurationField, type DurationTexts } from './alertRuleDurations'

const HINTS: Record<DurationField, string> = {
  for_minutes: 'しきい値以上がこの時間続いたら発火します。',
  resolve_minutes: 'しきい値未満がこの時間続いたら解消します。',
}

/**
 * メトリクスのルールの続いた時間の条件（Issue #576 の A2）。追加のフォームと一覧の行で使う。
 * 理由・欄の説明・共通の注記を、すべて `aria-describedby` で欄に結び付ける（理由を先に読む）。
 */
export function AlertRuleDurationFields({ values, errors, fieldId, ruleName, readOnly, onChange }: {
  values: DurationTexts
  errors: FieldErrors<DurationField>
  /** 欄の id（呼び出し側が、誤りのある欄へフォーカスを移すのに使う） */
  fieldId: (field: DurationField) => string
  ruleName?: string
  readOnly?: boolean
  onChange: (field: DurationField, text: string) => void
}) {
  const noteId = useId()
  return (
    <div className="alert-rule-durations">
      <div className="alert-rule-durations__fields">
        {DURATION_FIELDS.map((field) => {
          const id = fieldId(field)
          const error = errors[field]
          return (
            <div key={field} className="form-grid__field">
              <label>
                {DURATION_LABELS[field]}
                <input
                  id={id}
                  type="text"
                  inputMode="numeric"
                  autoComplete="off"
                  placeholder="すぐ"
                  value={values[field]}
                  readOnly={readOnly}
                  aria-label={ruleName ? `${ruleName} の${DURATION_LABELS[field]}` : undefined}
                  aria-invalid={error ? 'true' : undefined}
                  aria-describedby={`${error ? `${id}-error ` : ''}${id}-hint ${noteId}`}
                  onChange={(e) => onChange(field, e.target.value)}
                />
              </label>
              {error && <p id={`${id}-error`} className="field-error">{error}</p>}
              <p id={`${id}-hint`} className="hint">{HINTS[field]}</p>
            </div>
          )
        })}
      </div>
      <p id={noteId} className="hint">空か 0 のときは、1 回の計測ですぐに切り替えます。収集の間隔より短くは測れません。</p>
      <details className="hint">
        <summary>続いた時間の測り方</summary>
        <p>
          続いている間の最初の計測から、最新の計測までの長さで判定します。1 分以上を指定すると、計測が 2 回以上要ります。計測が長く途切れると（普段の間隔の 3 倍か、既定で 15 分の鮮度の上限の、長いほうを超えたとき）、途切れた後から測り直します。長い時間を多くの対象に付けると、判定の処理が重くなります。収集の間隔が短いほど重くなります。
        </p>
      </details>
    </div>
  )
}
