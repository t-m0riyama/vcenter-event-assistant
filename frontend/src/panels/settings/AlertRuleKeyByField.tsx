import { useId } from 'react'
import type { AlertRuleKeyBy } from './alertRuleDrafts'

const KEY_BY_LABELS: Record<AlertRuleKeyBy, string> = {
  event_type: 'イベント種別ごと',
  entity: '対象ごと',
}

const KEY_BY_HINTS: Record<AlertRuleKeyBy, string> = {
  event_type: 'イベント種別ごとに 1 件のアラートにします。別の vCenter や対象で起きた同じ種別のイベントも、同じアラートにまとめます。自動では解消しません。通知履歴の「解消」で、手で解消します。',
  entity: 'vCenter・対象（ホストや VM など）・イベント種別の組ごとに、別のアラートにします。該当するイベントが評価ウィンドウ（既定 1 時間）から無くなると、通知を出さずに自動で解消します。',
}

const SWITCH_EFFECT = '次の評価で、発火中のアラートを通知を出さずに解消します。評価ウィンドウに残っているイベントで、もう一度通知が出ることがあります。'

/**
 * イベントスコアのルールのアラートの分け方（Issue #576 の B3）。追加のフォームと一覧の行で使う。
 * 選んだ分け方の説明・切り替えの注意・畳んだ説明を、`aria-describedby` で欄に結び付ける（閉じていても読み上げる）。
 * 注意を出している間は、畳んだ説明の同じ文を結び付けない（2 回読み上げない）。
 */
export function AlertRuleKeyByField({ value, stored, ruleName, disabled, onChange }: {
  value: AlertRuleKeyBy
  /** 保存されている分け方。違う値を選んでいる間だけ、切り替えの注意を出す（追加では渡さない） */
  stored?: AlertRuleKeyBy
  ruleName?: string
  disabled?: boolean
  onChange: (value: AlertRuleKeyBy) => void
}) {
  const id = useId()
  const switching = stored !== undefined && stored !== value
  return (
    <div className="form-grid__field alert-rule-key-by">
      <label>
        アラートの分け方
        <select
          value={value}
          disabled={disabled}
          aria-label={ruleName ? `${ruleName} のアラートの分け方` : undefined}
          aria-describedby={switching
            ? `${id}-hint ${id}-switch ${id}-entity ${id}-disabled`
            : `${id}-hint ${id}-entity ${id}-change ${id}-disabled`}
          onChange={(e) => onChange(e.target.value as AlertRuleKeyBy)}
        >
          {Object.entries(KEY_BY_LABELS).map(([keyBy, label]) => (
            <option key={keyBy} value={keyBy}>{label}</option>
          ))}
        </select>
      </label>
      <p id={`${id}-hint`} className="hint">{KEY_BY_HINTS[value]}</p>
      {switching && <p id={`${id}-switch`} className="hint alert-rule-key-by__switch">保存すると、{SWITCH_EFFECT}</p>}
      <details className="hint">
        <summary>分け方の説明</summary>
        <div id={`${id}-entity`}>
          <p>対象ごとでは、次のようになります。</p>
          <ul>
            <li>発火の通知は、1 つのルールで 10 分に 20 件までです。超えた新しい発火は、送らずに通知履歴に残します。</li>
            <li>再通知間隔は、解消の後も効きます。</li>
            <li>イベントの収集が止まったときも、イベントが無くなったとみなして解消します。</li>
          </ul>
        </div>
        <p id={`${id}-change`}>分け方を変えて保存すると、{SWITCH_EFFECT}</p>
        <p id={`${id}-disabled`}>ルールが無効の間は解消しません（有効に戻した後の評価で解消します）。</p>
      </details>
    </div>
  )
}
