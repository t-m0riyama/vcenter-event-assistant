import { useId } from 'react'

import type { IncidentLlmPreview } from '../../api/schemas/incidentLlmTexts'
import { AnonymizedText } from '../../components/AnonymizedText'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'

const SCOPE_LABELS = { all: '対象を絞らない', linked: '紐付いた対象に絞る' } as const
const number = (value: number) => value.toLocaleString('ja-JP')

/** プレビューで省いたもの・切ったものの注記。無いものは出さない（計画書 3.2・8.2・9.6）。 */
function previewNotes(preview: IncidentLlmPreview, vcenterName: (id: string) => string, timeZone: string) {
  const notes: string[] = []
  if (preview.period_clipped_from) {
    notes.push(`期間が 90 日を超えるため、終わりから 90 日に切りました（元の始まり: ${formatIsoInTimeZone(preview.period_clipped_from, timeZone)}）。`)
  }
  // 範囲で変わるのはタイムラインの区画だけで、インシデントの写しはどちらでも送る（計画書 3.2）。
  // 絞らないときは vCenter ごと、絞るときは対象ごとに区画を作るので、選び方に使ったほうの注記だけを出す。
  if (preview.target_scope === 'all' && preview.vcenters_dropped.length > 0) {
    notes.push(`タイムラインの区画を作らなかった vCenter: ${preview.vcenters_dropped.map(vcenterName).join('、')}（写しの多い 3 台まで作ります。写しは送ります）。`)
  }
  if (preview.target_scope === 'linked' && preview.targets_dropped.length > 0) {
    notes.push(`タイムラインの区画を作らなかった対象: ${preview.targets_dropped.map((t) => t.entity_name ?? t.entity_moid).join('、')}（写しの多い 5 つまで作ります。写しは送ります）。`)
  }
  if (preview.target_scope === 'linked' && preview.unidentified_copies > 0) {
    notes.push(`対象を特定できない写し ${number(preview.unidentified_copies)} 件（ログと、対象の無いイベント・通知）からは、タイムラインの区画を作りません（写しは送ります）。`)
  }
  if (preview.omitted_sections.length > 0) {
    notes.push(`行数が多すぎて省いた区画: ${number(preview.omitted_sections.length)}`)
  }
  const timelines = preview.token_trimmed.timelines ?? 0
  const saved = preview.token_trimmed.saved_results ?? 0
  if (timelines + saved > 0) {
    notes.push(`トークンの上限に収めるため、区画 ${number(timelines)} 件と保存した結果 ${number(saved)} 件を外しました。`)
  }
  if (preview.unreadable_saved_results > 0) {
    notes.push(`読めなかった保存の結果 ${number(preview.unreadable_saved_results)} 件は送りません。`)
  }
  if (preview.excluded_alert_evidence_results > 0) {
    notes.push(`発火時の材料を集めた自動のスナップショットの結果 ${number(preview.excluded_alert_evidence_results)} 件は送りません。`)
  }
  if (preview.copies_only) {
    notes.push('期間がイベントの保持期間より前のため、インシデントの写しと保存した結果だけで作りました。')
  }
  return notes
}

/**
 * 送る内容の確認。送る構造（匿名化した後）と、トークンと元の名前の対応表を分けて出す。対応表は画面に出すだけで、
 * LLM には送らない（計画書 13.12）。見積もりのトークン数は出すが、金額は出さない（13.10）。
 */
export function LlmPreview({ preview, incidentLabel, authEnabled, vcenterName, timeZone }: {
  preview: IncidentLlmPreview
  /** 選んだインシデント（件名・開始・短い ID）。件名は LLM に送らない。 */
  incidentLabel: string
  authEnabled: boolean
  vcenterName: (id: string) => string
  timeZone: string
}) {
  const headingId = useId()
  const sentId = useId()
  const mapId = useId()
  const over = preview.estimated_input_tokens > preview.max_input_tokens
  const notes = previewNotes(preview, vcenterName, timeZone)
  const sent = JSON.stringify(preview.payload, null, 2)
  return (
    <section className="llm-preview" aria-labelledby={headingId}>
      <h4 id={headingId}>送る内容の確認</h4>
      <ul className="llm-preview__facts">
        <li>インシデント: {incidentLabel}。件名は LLM に送りません。</li>
        <li>対象の範囲: {SCOPE_LABELS[preview.target_scope]}</li>
        <li>期間: {formatIsoInTimeZone(preview.period_from, timeZone)} 〜 {formatIsoInTimeZone(preview.period_to, timeZone)}</li>
        <li>
          見積もりの入力トークン数: {number(preview.estimated_input_tokens)}（上限 {number(preview.max_input_tokens)}）
          {over && (
            <strong className="llm-preview__over">
              {preview.target_scope === 'all'
                ? '上限を超えています。「紐付いた対象に絞る」で減らせます。'
                : '上限を超えています。すでに紐付いた対象に絞っています。'}
            </strong>
          )}
        </li>
      </ul>
      {notes.length > 0 && <ul className="llm-preview__notes">{notes.map((note) => <li key={note}>{note}</li>)}</ul>}
      <p className="hint">
        イベントの種別は置き換えずにそのまま送ります。種別には、プラグインや他社の製品が入れた文字列も含まれます。
        名前（ホスト・VM・データストアなど）は、元の名前の代わりにトークン（<code>__LM_…__</code>）で送ります。
      </p>
      <p className="hint">
        このプレビューは {formatIsoInTimeZone(preview.expires_at, timeZone)} まで有効で、生成に 1 回だけ使えます。
        期限が切れたら、作り直してください。
        {!authEnabled && ' 認証が無効のため、同じインシデントでは、後に作ったプレビューが前のプレビューを無効にします（利用者を区別できないため）。'}
      </p>
      <div className="llm-preview__columns">
        <section className="llm-preview__sent" aria-labelledby={sentId}>
          <h5 id={sentId}>LLM に送る内容</h5>
          <p className="hint">
            {number(sent.length)} 字・{number(sent.split('\n').length)} 行です。枠の中をスクロールすると全部を見られます。
            このほかに、決まった指示の文を送ります。
          </p>
          <pre className="code-block llm-preview__payload">
            <AnonymizedText text={sent} />
          </pre>
        </section>
        <section className="llm-preview__map" aria-labelledby={mapId}>
          <h5 id={mapId}>トークンと元の名前の対応（LLM には送りません）</h5>
          {preview.token_map.length === 0 ? <p className="hint">置き換えた名前はありません。</p> : (
            <div className="table-scroll">
              <table className="llm-preview__map-table">
                <thead><tr><th scope="col">トークン</th><th scope="col">元の名前</th></tr></thead>
                <tbody>
                  {preview.token_map.map(({ token, original }) => (
                    <tr key={token}><td className="llm-preview__token"><code>{token}</code></td><td>{original}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </section>
  )
}
