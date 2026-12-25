import { useId, useState } from 'react'
import { MAX_EXCLUDED_EVENT_TYPE_CHARS, MAX_EXCLUDED_EVENT_TYPES } from '../../api/schemas/alerts'
import { appendExcludedType, CANDIDATE_FIELD, EXCLUDED_TYPES_LABEL, parseExcludedTypes, sameExcludedTypes, type BaselineField } from './alertRuleBaseline'

const PENDING_TEXT = '「加える」を押すまで、除く種別には入りません。'

/**
 * 平常との比較のルールで除く種別と、知らせ方の説明（Issue #576 の D2）。追加のフォームと一覧の行で使う。
 * 除く種別は 1 行に 1 つ書く。名前は完全一致なので、記録のある種別から選んで加える欄も添える（変えられない人には出さない）。
 */
export function AlertRuleBaselineFields({
  value, stored, error, liveError = false, candidate, candidateError, fieldId, listId, ruleName, ruleEnabled = true, canEdit = true, busy = false,
  onChange, onCandidateChange,
}: {
  value: string
  /** 保存されている種別。加えている間だけ、保存すると起きることを出す（追加では渡さない） */
  stored?: readonly string[]
  error?: string
  /** 理由が出たその場で読み上げるか（保存で欄へ移って読む理由では、重ねない） */
  liveError?: boolean
  /** 候補の欄の文字。残したまま保存すると除いたつもりになるので、呼び出し側が持って止める */
  candidate: string
  candidateError?: string
  /** 欄の id（呼び出し側が、誤りのある欄へフォーカスを移すのに使う） */
  fieldId: (field: BaselineField | typeof CANDIDATE_FIELD) => string
  /** 記録のある種別の `datalist` の id */
  listId: string
  ruleName?: string
  /** ルールが有効か（無効の間は評価しないので、解消もしない） */
  ruleEnabled?: boolean
  canEdit?: boolean
  /** 保存の間（変えられない） */
  busy?: boolean
  onChange: (text: string) => void
  onCandidateChange: (text: string) => void
}) {
  const id = useId()
  /** 直前に加えた種別。欄から消えたら（手で消した・下書きを破棄した・追加して空に戻った）文も消す。 */
  const [last, setLast] = useState<{ type: string; already: boolean } | null>(null)
  const fieldName = fieldId('exclude_event_types')
  const types = parseExcludedTypes(value)
  const candidateName = fieldId(CANDIDATE_FIELD)
  const storedText = stored?.join('\n')
  const storedTypes = storedText === undefined ? types : parseExcludedTypes(storedText)
  // 変えていなければ、保存されている並びで数える（改行を含む種別は、欄では 2 行に見える）。
  const count = stored && storedText !== undefined && sameExcludedTypes(storedText, value) ? stored.length : types.length
  const adding = types.some((type) => !storedTypes.includes(type))
  const readOnly = !canEdit || busy
  const result = last && types.includes(last.type) ? `「${last.type}」${last.already ? 'は、もう入っています。' : 'を加えました。'}` : ''

  const add = () => {
    const type = candidate.trim()
    if (type === '' || readOnly) return
    const next = appendExcludedType(value, type)
    if (next !== null) onChange(next)
    setLast({ type, already: next === null })
    onCandidateChange('')
  }

  return (
    <div className="form-grid__field alert-rule-baseline">
      <p id={`${id}-about`} className="hint">
        過去の週の同じ曜日・同じ時間帯より多く起きているイベントの種別を、vCenter ごとに知らせます。使い始めの約 2 週間は、比べる過去が足りないため発火しません。
      </p>
      <label>
        {EXCLUDED_TYPES_LABEL}
        <textarea
          id={fieldName}
          rows={4}
          value={value}
          readOnly={readOnly}
          spellCheck={false}
          autoCapitalize="off"
          placeholder="例: vim.event.UserLoginSessionEvent"
          aria-label={ruleName ? `${ruleName} の${EXCLUDED_TYPES_LABEL}` : undefined}
          aria-invalid={error ? 'true' : undefined}
          aria-describedby={[
            error && `${fieldName}-error`, `${id}-hint`, adding && `${id}-adding`, `${id}-about`, `${id}-more`,
          ].filter(Boolean).join(' ')}
          onChange={(e) => onChange(e.target.value)}
        />
      </label>
      {error && <p id={`${fieldName}-error`} className="field-error" role={liveError ? 'alert' : undefined}>{error}</p>}
      <p id={`${id}-hint`} className="hint">
        知らせたくない種別を、完全に一致する名前で書きます（{MAX_EXCLUDED_EVENT_TYPES} 件まで、1 件 {MAX_EXCLUDED_EVENT_TYPE_CHARS} 文字まで）。空の行と重複は、保存のときに除きます。今は {count} 件です。
      </p>
      {canEdit && (
        <>
          <div className="alert-rule-baseline__add">
            <label>
              記録のある種別から探す
              <input
                id={candidateName}
                type="text"
                list={listId}
                autoComplete="off"
                value={candidate}
                readOnly={busy}
                aria-label={ruleName ? `${ruleName} の除く種別を、記録のある種別から探す` : undefined}
                aria-invalid={candidateError ? 'true' : undefined}
                aria-describedby={candidateError ? `${candidateName}-error` : `${id}-result`}
                onChange={(e) => onCandidateChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || e.nativeEvent.isComposing) return
                  // 追加のフォームを送らない。
                  e.preventDefault()
                  add()
                }}
              />
            </label>
            <button
              type="button"
              className="btn btn--gray"
              disabled={busy}
              aria-label={ruleName ? `${ruleName} の除く種別に加える` : '除く種別に加える'}
              onClick={add}
            >
              加える
            </button>
          </div>
          {candidateError && <p id={`${candidateName}-error`} className="field-error">{candidateError}</p>}
          <p id={`${id}-result`} className="hint" role="status">{candidateError ? '' : candidate.trim() ? PENDING_TEXT : result}</p>
        </>
      )}
      {/* 加えたその場で読み上げるよう、領域は常に置く。 */}
      <div aria-live="polite">
        {adding && (
          <p id={`${id}-adding`} className="hint alert-rule-baseline__adding">
            {ruleEnabled
              ? '保存すると、加えた種別で発火中のアラートを、次の評価で通知を出さずに解消します。'
              : '保存すると、加えた種別で発火中のアラートを、ルールを有効に戻した後の評価で、通知を出さずに解消します。'}
          </p>
        )}
      </div>
      <details className="hint">
        <summary>知らせ方の説明</summary>
        <ul id={`${id}-more`}>
          <li>vCenter と種別の組ごとに 1 件のアラートにし、発火したときに 1 回だけ知らせます。続いている間は、件数が増えても知らせません（判定が 2 時間以上あいた後にまだ多いと、もう 1 通届きます）。</li>
          <li>多くなくなると、通知を出さずに解消します。回復は知らせません。手では解消できません。</li>
          <li>後から足したコレクタの種別も、2 週分の記録がたまるまで発火しません。</li>
          <li>同じ異常が翌週も続くと、それが平常になり、発火しなくなります。</li>
          <li>発火は、通知履歴・概要・タイムラインに出ます。対象の詳細には出ません。</li>
          <li>発火の通知は、1 つのルールで 10 分に 20 件までです。超えた発火は、送らずに通知履歴に残します。</li>
        </ul>
      </details>
    </div>
  )
}
