import { type Ref, useId } from 'react'

import { INCIDENT_ENTRY_MAX_LENGTH } from '../../api/schemas/incidents'
import { TextLengthHint } from './TextLengthHint'

/** 経過へ写す前の書きかけ。1 つの下書きは 1 つの文から作る（送るときに文の ID を添えるため）。 */
export type LlmEntryDraft = { textId: number; source: string; body: string; error: string | null }

/** LLM の文を経過へ写す前に、利用者が確かめて直す欄（計画書 5.5・6.3）。手で書くメモの欄とは分ける。 */
export function LlmEntryCopyForm({ draft, busy, sending, rootRef, bodyRef, onChange, onSubmit, onCancel }: {
  draft: LlmEntryDraft
  busy: boolean
  sending: boolean
  rootRef: Ref<HTMLDivElement>
  bodyRef: Ref<HTMLTextAreaElement>
  onChange: (body: string) => void
  onSubmit: () => void
  onCancel: () => void
}) {
  const id = useId()
  const invalid = draft.body.trim() === '' || draft.body.length > INCIDENT_ENTRY_MAX_LENGTH
  return (
    <div ref={rootRef} className="incident-llm-copy">
      <form className="incident-note-form" aria-labelledby={`${id}-title`} onSubmit={(event) => {
        event.preventDefault()
        if (!busy && !invalid) onSubmit()
      }}>
        <h4 id={`${id}-title`}>LLM の文を経過へ写す</h4>
        <p className="hint incident-text">元の文: {draft.source}</p>
        <p className="hint" id={`${id}-note`}>内容を確かめ、必要なら直してから写してください。写すまで保存されません。写した行には「LLM の文（写し）」の印が付きます。</p>
        <label>経過に写す文
          <textarea ref={bodyRef} rows={8} value={draft.body} readOnly={sending} aria-invalid={draft.body.length > INCIDENT_ENTRY_MAX_LENGTH}
            aria-describedby={`${id}-length ${id}-note`} onChange={(event) => onChange(event.target.value)} />
        </label>
        <TextLengthHint id={`${id}-length`} length={draft.body.length} max={INCIDENT_ENTRY_MAX_LENGTH} />
        {draft.error !== null && <p className="error-banner" role="alert">{draft.error}</p>}
        <div className="incident-actions">
          {/* 送っている間もフォーカスを失わないよう、disabled にしない。 */}
          <button type="submit" className="btn btn--filled" disabled={invalid} aria-disabled={busy ? 'true' : undefined}>
            {sending ? '写しています…' : '経過へ写す'}
          </button>
          <button type="button" className="btn btn--gray" aria-disabled={busy ? 'true' : undefined}
            onClick={() => { if (!busy) onCancel() }}>写すのをやめる</button>
        </div>
      </form>
    </div>
  )
}
