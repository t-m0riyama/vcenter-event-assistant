import './LlmResult.css'

import { type ReactNode, type Ref, useId } from 'react'

import type { IncidentLlmEvidence, IncidentLlmText } from '../../api/schemas/incidentLlmTexts'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { INCIDENT_LLM_KIND_LABELS } from '../incidents/incidentLabels'

export type LlmSectionKey = keyof IncidentLlmText['body']
const SECTIONS = [
  ['period_summary', '期間のまとめ'],
  ['suspects', '疑う点'],
  ['next_checks', '次に確かめること'],
] as const

/** 根拠の ref は種類と ID だけで vCenter・対象を持たない（名前を残さないため）ので、時刻の前後だけで開く。 */
const LINK_TITLE = 'タイムラインで開きます（今のタイムラインの条件を置き換えます）'

export type LlmResultProps = {
  text: IncidentLlmText
  /** 根拠が無い・形が崩れていたため保存しなかった出力の項目の数（生成の応答だけにある。保存した文を読み直したときは null）。 */
  dropped: number | null
  timeZone: string
  /** 送り終えたときに読み上げの位置を移す先（見出し）。 */
  headingRef?: Ref<HTMLHeadingElement>
  /** 根拠の出し方を差し替える（インシデントの詳細では、紐付けた行へ移る）。undefined を返した根拠は、既定の出し方にする。 */
  renderEvidence?: (item: IncidentLlmEvidence, text: IncidentLlmText) => ReactNode | undefined
  /** 根拠のリンクの説明。`renderEvidence` と一緒に差し替える。 */
  evidenceHint?: string
  /** 文のある区画の下に出す操作（インシデントの詳細の「写す」）。 */
  sectionActions?: (key: LlmSectionKey, label: string, text: IncidentLlmText) => ReactNode
}

/**
 * LLM が作った文（Issue #555 の PR E2）。区画ごとの文と、文ごとの根拠の行を出す。
 * 文は文字のまま描画する（Markdown や HTML として解釈しない。計画書 9.6）。
 */
export function LlmResult({
  text, dropped, timeZone, headingRef, renderEvidence, sectionActions,
  evidenceHint = '根拠のリンクを開くと、今のタイムラインの期間と条件を、その行の時刻の前後に置き換えます。',
}: LlmResultProps) {
  const headingId = useId()
  const evidence = new Map(text.evidence.map((item) => [item.id, item]))
  return (
    <section className="llm-result" aria-labelledby={headingId}>
      <h4 id={headingId} ref={headingRef} tabIndex={-1}>LLM の文（{INCIDENT_LLM_KIND_LABELS[text.kind]}）</h4>
      <p className="llm-result__caution">
        {'LLM が書いた文です。原因を断定するものではありません。名前は、LLM が書いたトークンを元の名前に戻したもので、取り違えは検出できません。根拠の行のリンクで確かめてください。'}
      </p>
      <p className="hint llm-result__meta">
        モデル: {text.provider} / {text.model}・生成: {formatIsoInTimeZone(text.generated_at, timeZone)}（{text.generated_by}）
      </p>
      {dropped !== null && dropped > 0 && (
        <p className="hint">LLM の出力のうち {dropped} 件は、根拠が無い・形が崩れていたため表示していません。</p>
      )}
      <p className="hint">{evidenceHint}</p>
      {SECTIONS.map(([key, label]) => {
        const sentences = text.body[key]
        const id = `${headingId}-${key}`
        return (
          <div key={key} className="llm-result__section">
            <h5 id={id}>{label}</h5>
            {sentences.length === 0 ? (
              <p className="hint">
                {dropped !== null && dropped > 0 ? 'この区画の文はありません（検証で捨てた項目があります）。' : 'この区画の文はありません。'}
              </p>
            ) : (
              <ol aria-labelledby={id}>
                {sentences.map((sentence, index) => (
                  <li key={index}>
                    <p className="llm-result__text">
                      {sentence.text}
                      {sentence.truncated && <span className="hint">（300 字で切りました）</span>}
                    </p>
                    <p className="llm-result__refs">根拠:{' '}
                      {sentence.refs.map((ref, refIndex) => {
                        const item = evidence.get(ref)
                        const label = item?.label || ref
                        return (
                          <span key={ref}>
                            {refIndex > 0 && '・'}
                            {(item && renderEvidence?.(item, text)) ?? (item?.occurred_at_utc
                              ? <TimelineLink at={item.occurred_at_utc} ariaLabel={`根拠 ${label} をタイムラインで見る`} title={LINK_TITLE}>{label}</TimelineLink>
                              : <span>{label}</span>)}
                          </span>
                        )
                      })}
                    </p>
                  </li>
                ))}
              </ol>
            )}
            {sentences.length > 0 && sectionActions?.(key, label, text)}
          </div>
        )
      })}
    </section>
  )
}
