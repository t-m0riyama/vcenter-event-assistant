import { useId } from 'react'

import type { IncidentLlmText } from '../../api/schemas/incidentLlmTexts'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { INCIDENT_LLM_KIND_LABELS } from '../incidents/incidentLabels'

const SECTIONS = [
  ['period_summary', '期間のまとめ'],
  ['suspects', '疑う点'],
  ['next_checks', '次に確かめること'],
] as const

/**
 * LLM が作った文（Issue #555 の PR E2）。区画ごとの文と、文ごとの根拠の行を出す。
 * 文は文字のまま描画する（Markdown や HTML として解釈しない。計画書 9.6）。
 */
export function LlmResult({ text, dropped, timeZone }: {
  text: IncidentLlmText
  /** 根拠が無い・形が崩れていたため保存しなかった出力の項目の数（生成の応答だけにある）。 */
  dropped: number
  timeZone: string
}) {
  const headingId = useId()
  const evidence = new Map(text.evidence.map((item) => [item.id, item]))
  return (
    <section className="llm-result" aria-labelledby={headingId}>
      <h4 id={headingId}>LLM の文（{INCIDENT_LLM_KIND_LABELS[text.kind]}）</h4>
      <p className="llm-result__caution">
        LLM が書いた文です。原因を断定するものではありません。名前は、LLM が書いたトークンを元の名前に戻したもので、
        取り違えは検出できません。根拠の行のリンクで確かめてください。
      </p>
      <p className="hint">
        モデル: {text.provider} / {text.model}・生成: {formatIsoInTimeZone(text.generated_at, timeZone)}（{text.generated_by}）
      </p>
      {dropped > 0 && (
        <p className="hint">LLM の出力のうち {dropped} 件は、根拠が無い・形が崩れていたため表示していません。</p>
      )}
      {SECTIONS.map(([key, label]) => {
        const sentences = text.body[key]
        const id = `${headingId}-${key}`
        return (
          <div key={key} className="llm-result__section">
            <h5 id={id}>{label}</h5>
            {sentences.length === 0 ? <p className="hint">この区画の文はありません。</p> : (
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
                            {item?.occurred_at_utc
                              ? <TimelineLink at={item.occurred_at_utc} ariaLabel={`根拠 ${label} をタイムラインで見る`}>{label}</TimelineLink>
                              : <span>{label}</span>}
                          </span>
                        )
                      })}
                    </p>
                  </li>
                ))}
              </ol>
            )}
          </div>
        )
      })}
    </section>
  )
}
