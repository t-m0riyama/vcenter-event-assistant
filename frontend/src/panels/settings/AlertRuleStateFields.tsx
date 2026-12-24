import { useId } from 'react'
import { ENTITY_STATE_CONDITIONS } from '../../api/schemas/alerts'
import { isStateCondition, stateConditionLabel, type StateCondition } from '../../alerts/stateConditions'
import type { FieldErrors } from '../../hooks/useFieldErrors'
import {
  hasExpiryCondition,
  hasSensorCondition,
  STATE_FIELD_LABELS,
  type SensorLevel,
  type StateField,
  type StateValues,
} from './alertRuleStates'

const HINTS: Record<StateCondition, string> = {
  time_skew: 'vCenter との時刻の差が、サーバーの設定（既定 30 秒）を超えている。',
  ntp_no_servers: 'NTP サーバーが 1 つも設定されていない（PTP のホストは除く）。',
  ntp_not_running: 'NTP サーバーの設定はあるが、サービスが動いていない（PTP のホストは除く）。',
  mount_inaccessible: 'マウントしているのに届かないデータストアがある。',
  sensor: 'ホストのセンサーかハードウェアの状態が、選んだ重さ以上になっている。',
  host_certificate: '期限が近いか、切れた。読むには Certificate.Manage の権限が要る。',
  vcenter_certificate: 'アプリがつないだ vCenter の証明書の期限が近いか、切れた。',
  license: 'ホスト・クラスタ・vCenter に割り当てたライセンスの期限が近いか、切れた。',
}

/**
 * 状態と期限のルールの条件と、期限の日数・センサーの重さ（Issue #576 の C3・C4）。追加のフォームと一覧の行で使う。
 * 理由は、条件では集まりと原因の条件のチェックボックス、日数では欄に結び付ける（fieldset にはフォーカスを移せない）。
 */
export function AlertRuleStateFields({ values, stored, errors, rejected = [], fieldId, ruleName, ruleEnabled = true, disabled, onChange }: {
  values: StateValues
  /** 保存されている条件。外している間だけ、保存すると起きることを出す（追加では渡さない） */
  stored?: readonly string[]
  errors: FieldErrors<StateField>
  /** サーバーが断った条件（`errors.conditions` がサーバーの理由のとき、印を付ける） */
  rejected?: readonly string[]
  /** 欄の id（呼び出し側が、誤りのある欄へフォーカスを移すのに使う）。条件は、原因の最初のチェックボックスに付ける */
  fieldId: (field: StateField) => string
  ruleName?: string
  /** ルールが有効か（無効の間は評価しないので、解消もしない） */
  ruleEnabled?: boolean
  disabled?: boolean
  onChange: (patch: Partial<StateValues>) => void
}) {
  const id = useId()
  const { conditions } = values
  const errorId = (field: StateField) => (errors[field] ? `${fieldId(field)}-error` : undefined)
  const describedBy = (...ids: (string | undefined)[]) => ids.filter(Boolean).join(' ')
  // この版で使えない条件も、外せるように並べる。外しても、保存するまでは残す（欄が消えると、フォーカスを失って戻せない）。
  const options = [...new Set<string>([...ENTITY_STATE_CONDITIONS, ...(stored ?? []), ...conditions])]
  const isRemoved = (condition: string) => !!stored?.includes(condition) && !conditions.includes(condition)
  const removing = options.some(isRemoved)
  // 誤りの原因の条件。0 件のときは先頭。条件のせいでない理由（使えない設定が残っている）では、どれにも付けない。
  const invalid = !errors.conditions ? []
    : conditions.length === 0 ? options.slice(0, 1)
    : options.filter((condition) => conditions.includes(condition) && (!isStateCondition(condition) || rejected.includes(condition)))
  // 行では、最後の 1 つを外したときなどに、その場で理由が出る。追加では、押した後に理由を指す欄へ移る。
  const live = ruleName ? 'alert' : undefined

  return (
    <fieldset
      className="alert-rule-states"
      aria-describedby={describedBy(errorId('conditions'), `${id}-more`)}
    >
      <legend>{ruleName ? `${ruleName} の条件` : STATE_FIELD_LABELS.conditions}</legend>
      <div className="alert-rule-states__options">
        {options.map((condition) => (
          <div key={condition}>
            <label className="check">
              <input
                id={condition === invalid[0] ? fieldId('conditions') : undefined}
                type="checkbox"
                checked={conditions.includes(condition)}
                disabled={disabled}
                aria-invalid={invalid.includes(condition) ? 'true' : undefined}
                aria-describedby={describedBy(
                  invalid.includes(condition) ? errorId('conditions') : undefined,
                  isRemoved(condition) ? `${id}-removing` : undefined,
                  `${id}-${condition}`,
                )}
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
      {/* 外したその場で読み上げるよう、領域は常に置く。 */}
      <div aria-live="polite">
        {removing && (
          <p id={`${id}-removing`} className="hint alert-rule-states__removing">
            {ruleEnabled
              ? '保存すると、外した条件で発火中のアラートを、次の評価で通知を出さずに解消します。'
              : '保存すると、外した条件で発火中のアラートを、ルールを有効に戻した後の評価で、通知を出さずに解消します。'}
          </p>
        )}
      </div>
      {hasSensorCondition(conditions) && (
        <div className="form-grid__field alert-rule-states__level">
          <label>
            {STATE_FIELD_LABELS.sensor_level}
            <select
              id={fieldId('sensor_level')}
              value={values.sensor_level}
              disabled={disabled}
              aria-label={ruleName ? `${ruleName} の${STATE_FIELD_LABELS.sensor_level}` : undefined}
              aria-invalid={errors.sensor_level ? 'true' : undefined}
              aria-describedby={describedBy(errorId('sensor_level'), `${id}-level`)}
              onChange={(e) => onChange({ sensor_level: e.target.value as SensorLevel })}
            >
              <option value="red">赤（異常）だけ</option>
              <option value="yellow">黄（警告）と赤（異常）</option>
            </select>
          </label>
          {errors.sensor_level && <p id={errorId('sensor_level')} className="field-error">{errors.sensor_level}</p>}
          <p id={`${id}-level`} className="hint">
            センサーの情報を返さないホストは判定できず、知らせません。返るかどうかは、対象の詳細の「センサー」で確かめられます。
          </p>
        </div>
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
              readOnly={disabled}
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
          <li>対象と条件の組ごとに、1 件のアラートにします。センサーは、いくつ悪くてもホストごとに 1 件です。</li>
          <li>期限のほかの条件は、2 回続けて同じ結果を確かめてから、発火と回復を知らせます。既定の間隔では、最大で約 30 分遅れます。</li>
          <li>期限の条件は、期限が近づいたときと切れたときに、1 通ずつ知らせます。センサーの条件は、黄から赤になったときに、もう一度知らせます。ほかに、続いている間の再通知はありません。</li>
          <li>値を読めないときは、回復とみなしません。発火中に 30 分（既定の間隔のとき）続くと、「データ古い」を知らせます。</li>
          <li>状態の分からないセンサーがあるホストでは、赤や黄が消えても回復を知らせず、「データ古い」のままになります。</li>
          <li>発火の通知は、1 つのルールで 10 分に 20 件までです。超えた発火は、送らずに通知履歴に残します。</li>
          <li>手では解消できません。条件から外すと、通知を出さずに解消します（ルールが無効の間は解消しません）。</li>
        </ul>
      </details>
    </fieldset>
  )
}
