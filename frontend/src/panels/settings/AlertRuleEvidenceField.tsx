import { useId } from 'react'
import type { AlertRuleRow } from '../../api/schemas'
import { EVIDENCE_EXPORT_NOTE, evidenceHint, evidenceStopped, type AlertEvidenceSettings } from './alertRuleEvidence'

/**
 * ルールの「発火の時点の材料を保存する」のチェック（Issue #577）。既定はオフで、admin だけが変えられる（呼び出し側が
 * `disabled` を渡す）。説明は畳み、閉じていても読み上げる（通知のまとめ方の欄と同じ形）。
 */
export function AlertRuleEvidenceField({ checked, ruleType, byEntity, ruleName, settings, disabled, onChange }: {
  checked: boolean
  ruleType: AlertRuleRow['rule_type']
  /** イベントスコアのルールが、対象ごとの分け方か（保存するものが変わる） */
  byEntity: boolean
  ruleName?: string
  settings: AlertEvidenceSettings | null | undefined
  disabled?: boolean
  onChange: (checked: boolean) => void
}) {
  const hintId = useId()
  const noteId = useId()
  return (
    <div className="form-grid__field alert-rule-evidence">
      <label className="check">
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          aria-label={ruleName ? `${ruleName} の発火の時点の材料を保存する` : undefined}
          aria-describedby={`${noteId} ${hintId}`}
          onChange={(e) => onChange(e.target.checked)}
        />
        発火の時点の材料を保存する
      </label>
      <p id={noteId} className="hint alert-rule-evidence__export">{EVIDENCE_EXPORT_NOTE}</p>
      {checked && evidenceStopped(settings) && (
        <p className="hint alert-rule-evidence__stopped">全体で止まっているため、今は保存しません。</p>
      )}
      <details className="hint alert-rule-evidence__more">
        <summary>保存するものの説明</summary>
        <p id={hintId}>{evidenceHint(settings, ruleType, byEntity)}</p>
      </details>
    </div>
  )
}
