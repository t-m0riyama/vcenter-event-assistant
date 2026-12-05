import { useId } from 'react'

import type { TimelineHighlights } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { incidentHash } from '../../routing/incidentHash'
import { TimelineIncidentButton } from './TimelineIncidentButtons'
import { timelineCardLinkSource, timelineRowLinkSource, TIMELINE_VIEWER_REASON } from './timelineEvidence'

type EvidenceClues = Pick<TimelineHighlights, 'first_signal' | 'config_changes'>
  & Partial<Pick<TimelineHighlights, 'detected_patterns'>>

export type RecordedEvidence = { incidentId: string; label: string }

type Candidate = NonNullable<ReturnType<typeof timelineCardLinkSource> | ReturnType<typeof timelineRowLinkSource>> & {
  summary: string
}

function evidenceCandidates(clues: EvidenceClues, timeZone: string): Candidate[] {
  const format = (at: string) => formatIsoInTimeZone(at, timeZone)
  const cards = [...(clues.detected_patterns ?? []), ...(clues.config_changes ?? [])]
  const candidates: Candidate[] = []
  for (const card of cards) {
    const link = timelineCardLinkSource(card)
    if (!link) continue
    const pattern = 'title' in card
    const timing = parseApiUtcInstantMs(card.first_utc) === parseApiUtcInstantMs(card.last_utc)
      ? format(card.first_utc)
      : `${format(card.first_utc)} ～ ${format(card.last_utc)}`
    const device = pattern && card.subject === 'device'
      ? card.device_id ? `デバイス ${card.device_id}` : 'デバイスを特定できません'
      : null
    candidates.push({
      ...link,
      summary: [
        `${pattern ? '障害パターン' : '構成変更'}「${link.source.label}」`,
        card.entity_name || card.entity_moid,
        card.vcenter_name || card.vcenter_id,
        device,
        timing,
        `${card.event_count} 件`,
        `先頭イベント ID ${card.event_ids[0]}`,
      ].filter(Boolean).join('・'),
    })
  }
  const first = clues.first_signal
  if (first) {
    const link = timelineRowLinkSource(first)
    if (link) candidates.push({
      ...link,
      summary: [
        `最初の兆候「${link.source.label}」`, first.entity_name, first.vcenter_name || first.vcenter_id,
        format(first.timestamp_utc), `${first.kind === 'event' ? 'イベント' : 'アラート'} ID ${link.source.items[0].id}`,
      ].filter(Boolean).join('・'),
    })
  }
  return candidates
}

function EvidenceCandidate({ candidate, disabledReasonId }: { candidate: Candidate; disabledReasonId?: string }) {
  const descriptionId = useId()
  const { summary, source, notice } = candidate
  return (
    <li>
      <p id={descriptionId}>{summary}</p>
      <TimelineIncidentButton
        source={source}
        notice={notice}
        describedBy={descriptionId}
        selectionSummary={summary}
        disabledReasonId={disabledReasonId}
      />
    </li>
  )
}

export function TimelineEvidenceSection({ clues, cluesUnavailableReason, timeZone, showingPreviousResult, evidence }: {
  clues: EvidenceClues | null
  cluesUnavailableReason?: string
  timeZone: string
  showingPreviousResult: boolean
  evidence: ReadonlyMap<string, RecordedEvidence>
}) {
  const id = useId()
  const canLink = useAuth().hasRole('operator')
  const candidates = new Map((clues ? evidenceCandidates(clues, timeZone) : []).map((candidate) => [
    JSON.stringify([candidate.summary, candidate.source]), candidate,
  ]))
  const disabledReasonId = !canLink && candidates.size > 0 ? `${id}-disabled` : undefined
  return (
    <section className="timeline-records__frame" aria-labelledby={`${id}-heading`}>
      <h3 id={`${id}-heading`} className="timeline-section-title">インシデントに記録</h3>
      <h4 id={`${id}-candidates`}>裏付けとして追加する候補</h4>
      {disabledReasonId && <p className="hint" id={disabledReasonId}>{TIMELINE_VIEWER_REASON}</p>}
      {showingPreviousResult && candidates.size > 0 && <p className="hint">表示中の前の結果から作った候補です。</p>}
      {clues === null ? <p className="hint">{cluesUnavailableReason ?? '手掛かりを読み込むと候補が出ます。'}</p> : candidates.size > 0 ? (
        <ul className="timeline-evidence__list" role="list" aria-labelledby={`${id}-candidates`}>
          {Array.from(candidates, ([key, candidate]) => (
            <EvidenceCandidate key={key} candidate={candidate} disabledReasonId={disabledReasonId} />
          ))}
        </ul>
      ) : <p className="hint">表示中の手掛かりに追加できる候補はありません。</p>}
      <h4 id={`${id}-linked`}>この画面から追加した証跡</h4>
      <p className="hint">この一覧は画面を再読み込みすると消えます。</p>
      {evidence.size > 0 ? (
        <ul className="timeline-evidence__list" role="list" aria-labelledby={`${id}-linked`}>
          {Array.from(evidence, ([key, { incidentId, label }]) => (
            <li key={key}>
              {label} <a className="timeline-link" href={incidentHash(incidentId)}>インシデントを開く（ID {incidentId}）</a>
            </li>
          ))}
        </ul>
      ) : <p className="hint">この画面から追加した証跡はまだありません。</p>}
    </section>
  )
}
