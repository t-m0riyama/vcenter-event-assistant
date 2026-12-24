import { useId } from 'react'
import { ENTITY_STATE_CONDITIONS } from '../../api/schemas/alerts'
import { isStateCondition, stateConditionLabel, type StateCondition } from '../../alerts/stateConditions'
import type { FieldErrors } from '../../hooks/useFieldErrors'
import { hasExpiryCondition, STATE_FIELD_LABELS, type StateField, type StateValues } from './alertRuleStates'

const HINTS: Record<StateCondition, string> = {
  time_skew: 'vCenter との時刻の差が、サーバーの設定（既定 30 秒）を超えている。',
  ntp_no_servers: 'NTP サーバーが 1 つも設定されていない（PTP のホストは除く）。',
  ntp_not_running: 'NTP サーバーの設定はあるが、サービスが動いていない（PTP のホストは除く）。',
  mount_inaccessible: 'マウントしているのに届かないデータストアがある。',
  host_certificate: '期限が近いか、切れた。読むには Certificate.Manage の権限が要る。',
  vcenter_certificate: 'アプリがつないだ vCenter の証明書の期限が近いか、切れた。',
  license: 'ホスト・クラスタ・vCenter に割り当てたライセンスの期限が近いか、切れた。',
}

/**
 * 状態と期限のルールの条件と、期限の日数（Issue #576 の C3）。追加のフォームと一覧の行で使う。
 * 理由は、条件では集まりと最初のチェックボックス、日数では欄に結び付ける（fieldset にはフォーカスを移せない）。
 */
export function AlertRuleStateFields({ values, stored, errors, fieldId, ruleName, disabled, onChange }: {
  values: StateValues
  /** 保存されている条件。外している間だけ、保存すると起きることを出す（追加では渡さない） */
  stored?: readonly string[]
  errors: FieldErrors<StateField>
  /** 欄の id（呼び出し側が、誤りのある欄へフォーカスを移すのに使う）。条件は最初のチェックボックスに付ける */
  fieldId: (field: StateField) => string
  ruleName?: string
  disabled?: boolean
  onChange: (patch: Partial<StateValues>) => void
}) {
  const id = useId()
  const { conditions } = values
  const errorId = (field: StateField) => (errors[field] ? `${fieldId(field)}-error` : undefined)
  const describedBy = (...ids: (string | undefined)[]) => ids.filter(Boolean).join(' ')
  // この版で使えない条件も、外せるように並べる。外しても、保存するまでは残す（欄が消えると、フォーカスを失って戻せない）。
  const options = [...new Set<string>([...ENTITY_STATE_CONDITIONS, ...(stored ?? []), ...conditions])]
  const removing = stored?.some((condition) => !conditions.includes(condition)) ?? false
  // 行では、最後の 1 つを外したときなどに、その場で理由が出る。追加では、押した後に理由を指す欄へ移る。
  const live = ruleName ? 'alert' : undefined

  return (
    <fieldset
      className="alert-rule-states"
      disabled={disabled}
      aria-describedby={describedBy(errorId('conditions'), removing ? `${id}-removing` : undefined, `${id}-more`)}
    >
      <legend>{ruleName ? `${ruleName} の条件` : STATE_FIELD_LABELS.conditions}</legend>
      <div className="alert-rule-states__options">
        {options.map((condition, index) => (
          <div key={condition}>
            <label className="check">
              <input
                id={index === 0 ? fieldId('conditions') : undefined}
                type="checkbox"
                checked={conditions.includes(condition)}
                aria-invalid={index === 0 && errors.conditions ? 'true' : undefined}
                aria-describedby={describedBy(index === 0 ? errorId('conditions') : undefined, `${id}-${condition}`)}
                onChange={(e) => onChange({
                  conditions: e.target.checked ? [...conditions, condition] : conditions.filter((value) => value !== condition),
                })}
              />
              {stateConditionLabel(condition)}
            </label>
            <p id={`${id}-${condition}`} className="hint">{isStateCondition(condition) ? HINTS[condition] : 'この版では使えない条件です。'}</p>
          </div>
        ))}
      </div>
      {errors.conditions && <p id={errorId('conditions')} className="field-error" role={live}>{errors.conditions}</p>}
      {removing && (
        <p id={`${id}-removing`} className="hint alert-rule-states__removing">
          保存すると、外した条件で発火中のアラートを、次の評価で通知を出さずに解消します。
        </p>
      )}
      {hasExpiryCondition(conditions) && (
        <div className="form-grid__field alert-rule-states__days">
          <label>
            {STATE_FIELD_LABELS.expiry_days}
            <input
              id={fieldId('expiry_days')}
              type="text"
              inputMode="numeric"
              autoComplete="off"
              placeholder="サーバーの設定"
              value={values.expiry_days}
              aria-label={ruleName ? `${ruleName} の${STATE_FIELD_LABELS.expiry_days}` : undefined}
              aria-invalid={errors.expiry_days ? 'true' : undefined}
              aria-describedby={describedBy(errorId('expiry_days'), `${id}-days`)}
              onChange={(e) => onChange({ expiry_days: e.target.value })}
            />
          </label>
          {errors.expiry_days && <p id={errorId('expiry_days')} className="field-error">{errors.expiry_days}</p>}
          <p id={`${id}-days`} className="hint">
            選んだ期限の条件に共通です。空のときは、サーバーの設定（INVENTORY_STATE_EXPIRY_WARN_DAYS。既定 30 日）を使います。
          </p>
        </div>
      )}
      <details className="hint">
        <summary>知らせ方の説明</summary>
        <ul id={`${id}-more`}>
          <li>対象と条件の組ごとに、1 件のアラートにします。</li>
          <li>期限のほかの条件は、2 回続けて同じ結果を確かめてから、発火と回復を知らせます。既定の間隔では、最大で約 30 分遅れます。</li>
          <li>期限の条件は、期限が近づいたときと切れたときに、1 通ずつ知らせます。続いている間の再通知は、どの条件にもありません。</li>
          <li>値を読めないときは、回復とみなしません。発火中に 30 分（既定の間隔のとき）続くと、「データ古い」を知らせます。</li>
          <li>発火の通知は、1 つのルールで 10 分に 20 件までです。超えた発火は、送らずに通知履歴に残します。</li>
          <li>手では解消できません。条件から外すと、通知を出さずに解消します（ルールが無効の間は解消しません）。</li>
        </ul>
      </details>
    </fieldset>
  )
}
