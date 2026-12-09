import { useId, useState } from 'react'

import type { TimelineDetectedPatternGroup, TimelineHighlights } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { incidentHash } from '../../routing/incidentHash'
import { IncidentLinkBatchButton } from '../incidents/IncidentLinkDialog'
import { patternGroupScopeLabel } from './clueSummary'
import { timelineCardLinkSource, timelineGroupLinkSource, timelineRowLinkSource, TIMELINE_VIEWER_REASON } from './timelineEvidence'

type EvidenceClues = Pick<TimelineHighlights, 'first_signal' | 'config_changes'>
  & Partial<Pick<TimelineHighlights, 'detected_patterns' | 'detected_pattern_rows'>>

export type RecordedEvidence = { incidentId: string; label: string }

type TimelineCard = Parameters<typeof timelineCardLinkSource>[0]

type Candidate = NonNullable<ReturnType<typeof timelineCardLinkSource> | ReturnType<typeof timelineRowLinkSource>> & {
  summary: string
}

function evidenceCandidates(clues: EvidenceClues, timeZone: string): Candidate[] {
  const format = (at: string) => formatIsoInTimeZone(at, timeZone)
  const timingOf = (first: string, last: string) => parseApiUtcInstantMs(first) === parseApiUtcInstantMs(last)
    ? format(first)
    : `${format(first)} ～ ${format(last)}`
  // カードと同じく、まとまりを 1 件の候補にし、カードと同じ行の順に並べる（Issue #573 の PR D）。
  // 行の項目が無い古い結果は今の検知から作る。
  const rows = clues.detected_pattern_rows ?? (clues.detected_patterns ?? []).map((detection) => ({ kind: 'detection' as const, detection }))
  const candidates: Candidate[] = []
  const pushCard = (card: TimelineCard) => {
    const link = timelineCardLinkSource(card)
    if (!link) return
    const pattern = 'title' in card
    const timing = timingOf(card.first_utc, card.last_utc)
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
  const pushGroup = (group: TimelineDetectedPatternGroup) => {
    const link = timelineGroupLinkSource(group)
    if (!link) return
    candidates.push({
      ...link,
      summary: [
        `障害パターン「${link.source.label}」`,
        patternGroupScopeLabel(group),
        group.vcenter_name || group.vcenter_id,
        timingOf(group.first_utc, group.last_utc),
        `${group.event_count} 件`,
        `先頭イベント ID ${link.source.items.map(({ id }) => id).join('、')}`,
      ].filter(Boolean).join('・'),
    })
  }
  for (const row of rows) {
    if (row.kind === 'group') pushGroup(row.group)
    else pushCard(row.detection)
  }
  for (const change of clues.config_changes ?? []) pushCard(change)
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

/**
 * 候補の 1 行。チェックボックスの名前に、候補を見分ける全文（イベント ID・デバイスなど）を持たせる。
 * 見た目は 1 行に収め、収まらない分は省いて title で全文を見せる（Issue #544）。
 */
function EvidenceCandidate({ candidate, checked, disabled, disabledReasonId, onChange }: {
  candidate: Candidate
  checked: boolean
  disabled: boolean
  disabledReasonId?: string
  onChange: (checked: boolean) => void
}) {
  const { summary } = candidate
  return (
    <li>
      <label className="timeline-evidence__candidate" title={summary}>
        <input type="checkbox" checked={checked} disabled={disabled} aria-describedby={disabledReasonId}
          onChange={(event) => onChange(event.target.checked)} />
        <span className="timeline-evidence__candidate-text">{summary}</span>
      </label>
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
  // 選んだ候補。読み込み中は前の結果の候補が残るので、選択も残る。
  // 候補が替わったら今の候補に無いキーを捨てる（候補が戻ったときに、前のチェックを黙って復活させない）。
  const [chosen, setChosen] = useState<ReadonlySet<string>>(() => new Set())
  const candidateKeys = JSON.stringify([...candidates.keys()])
  const [chosenFor, setChosenFor] = useState(candidateKeys)
  if (chosenFor !== candidateKeys) {
    setChosenFor(candidateKeys)
    if ([...chosen].some((key) => !candidates.has(key))) setChosen(new Set([...chosen].filter((key) => candidates.has(key))))
  }
  const selected = [...candidates].filter(([key]) => chosen.has(key)).map(([, candidate]) => candidate)
  const choose = (key: string, checked: boolean) => setChosen((previous) => {
    const next = new Set(previous)
    if (checked) next.add(key)
    else next.delete(key)
    return next
  })
  return (
    <section className="timeline-records__frame" aria-labelledby={`${id}-heading`}>
      <h3 id={`${id}-heading`} className="timeline-section-title">インシデントに記録</h3>
      <h4 id={`${id}-candidates`}>裏付けとして追加する候補</h4>
      {disabledReasonId && <p className="hint" id={disabledReasonId}>{TIMELINE_VIEWER_REASON}</p>}
      {showingPreviousResult && candidates.size > 0 && <p className="hint">表示中の前の結果から作った候補です。</p>}
      {clues === null ? <p className="hint">{cluesUnavailableReason ?? '手掛かりを読み込むと候補が出ます。'}</p> : candidates.size > 0 ? (
        <>
          <ul className="timeline-evidence__list timeline-evidence__candidates" role="list" aria-labelledby={`${id}-candidates`}>
            {Array.from(candidates, ([key, candidate]) => (
              <EvidenceCandidate key={key} candidate={candidate} checked={chosen.has(key)} disabled={!canLink}
                disabledReasonId={disabledReasonId} onChange={(checked) => choose(key, checked)} />
            ))}
          </ul>
          <p className="timeline-evidence__add">
            <IncidentLinkBatchButton
              batch={selected.map(({ source, notice, summary }) => ({ source, notice, summary }))}
              reason={canLink && selected.length === 0 ? '追加する候補を選んでください' : undefined}
              sharedReasonId={disabledReasonId}
              // 送ったら（途中の失敗を含む）選択を空にする。反映が分からない候補を同じ画面から送り直させない。
              onSubmitted={() => setChosen(new Set())}
            >
              選んだ {selected.length} 件をインシデントに追加
            </IncidentLinkBatchButton>
            <span className="hint" role="status">
              {selected.length > 0 && `${selected.length} 件を選んでいます`}
            </span>
          </p>
        </>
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
