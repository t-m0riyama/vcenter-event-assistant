import { useId } from 'react'
import {
  EMAIL_TARGET,
  effectiveTargets,
  isMissingTarget,
  targetOptions,
  toggleTarget,
  type AlertWebhooks,
  type NotifyTargets,
} from './alertRuleTargets'

const EARLIER_ALERTS = '前に知らせたアラートの回復などは、知らせた先に届くことがあります。'

/** 選んだ通知先で起きること。`saved` は、すでにあるルールか（前に知らせたアラートがありうる）。 */
function targetsWarning(targets: readonly string[], webhooks: AlertWebhooks, saved: boolean): string | null {
  if (targets.includes(EMAIL_TARGET)) return null
  const effect = targets.length === 0
    ? '通知先がありません。このルールの発火は、どこにも知らせません（通知履歴には残ります）。'
    : targets.every((target) => isMissingTarget(target, webhooks))
      ? '今の設定では、このルールの発火はどこにも届きません。'
      : 'メールが通知先に無いため、このルールの発火のメールは届きません。'
  return saved ? `${effect}${EARLIER_ALERTS}` : effect
}

/**
 * ルールの通知先の欄（Issue #576 の E4）。追加のフォームと一覧の行で使う。選択肢は、メールと、サーバーに設定した Webhook。
 * 設定に無い名前は、消さずに「サーバーの設定に無い」と添えて出す。注意は、変えたときに読み上げるよう `aria-live` に出す。
 */
export function AlertRuleTargetsField({ value, stored, webhooks, ruleName, disabled, onChange }: {
  value: NotifyTargets
  /** 保存してある値。追加では null（未設定） */
  stored: NotifyTargets
  webhooks: AlertWebhooks
  ruleName?: string
  disabled?: boolean
  onChange: (value: NotifyTargets) => void
}) {
  const hintId = useId()
  const selected = effectiveTargets(value)
  const warning = targetsWarning(selected, webhooks, ruleName !== undefined)
  return (
    <fieldset className="alert-rule-targets" disabled={disabled} aria-describedby={hintId}>
      <legend>{ruleName ? `${ruleName} の通知先` : '通知先'}</legend>
      <div className="alert-rule-targets__options">
        {targetOptions(webhooks, [stored, value]).map(({ target, label, note }) => (
          <label key={target} className="check">
            <input
              type="checkbox"
              checked={selected.includes(target)}
              onChange={(e) => onChange(toggleTarget(value, target, e.target.checked, stored))}
            />
            <span>{label}{note && `（${note}）`}</span>
          </label>
        ))}
      </div>
      <div aria-live="polite">
        {warning && <p className="hint alert-rule-targets__warning">{warning}</p>}
        {selected.some((target) => isMissingTarget(target, webhooks)) && (
          <p className="hint alert-rule-targets__warning">サーバーの設定に無い送り先には届きません。通知履歴には「未送信」と残ります。</p>
        )}
      </div>
      <p id={hintId} className="hint">
        {webhooks.status === 'loading' ? 'Webhook の送り先を読み込み中…'
          : webhooks.status === 'error' ? 'Webhook の送り先を取得できませんでした。メールと、保存してある通知先だけを出しています。画面を読み込み直すと、もう一度取得します。'
          : webhooks.items.length === 0 ? 'Webhook の送り先は、サーバーに設定されていません。サーバー管理者が ALERT_WEBHOOKS に設定すると、ここに出ます。'
          : 'Webhook の送り先は、サーバー管理者が ALERT_WEBHOOKS に設定したものです。'}
      </p>
    </fieldset>
  )
}
