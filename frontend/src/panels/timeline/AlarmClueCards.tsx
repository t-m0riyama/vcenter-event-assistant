import type { AlarmClueConditions, IncidentTimelineAlarmClues } from '../../api/schemas/incidentTimelineAlarmClues'
import { formatChartAxisTick, formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { ClueChronology, ConfigChangesCard, FirstSignalCard, NewEventTypesCard } from './TimelineHighlights'
import type { ClueActions, ClueTab } from './clueLinks'
import { logScopeNote, logsNotCollectedReason } from './logScopeNotes'
import { omittedKindLabels } from './timelineModel'
import { alarmClueWindowEndsNow } from './useAlarmClues'

type Props = {
  clues: IncidentTimelineAlarmClues
  tab: ClueTab
  loadedPeriod: { from: string; to: string }
  clueConditions: AlarmClueConditions
  clueActions: ClueActions
  timeZone: string
  onSetAnchor: (timestampUtc: string) => void
}

export function AlarmClueCards({ clues, tab, loadedPeriod, clueConditions, clueActions, timeZone, onSetAnchor }: Props) {
  const at = (iso: string) => formatChartAxisTick(parseApiUtcInstantMs(iso), timeZone, { omitMonthDay: true })
  const end = alarmClueWindowEndsNow(clues) ? `現在（取得時の ${at(clues.to_utc)}）まで` : '30 分後'
  const entity = clues.entity_name || clues.entity_moid
  const omitted = omittedKindLabels(clues.omitted_sources)
  const includesEvents = clueConditions.sources?.includes('event') !== false
  const eventsUnselected = !includesEvents && (tab === 'detection' || clues.new_event_types.length === 0)
  const logNote = clueConditions.sources?.includes('log') === false ? null : logScopeNote(logsNotCollectedReason({
    scope: clues.log_scope, entity: clues.entity_name, guessed: !clues.entity_name.trim(),
  }), 'alarmClues')
  const fromMs = parseApiUtcInstantMs(loadedPeriod.from)
  const toMs = parseApiUtcInstantMs(loadedPeriod.to)
  const canSetAnchor = (timestamp: string) => {
    const ms = parseApiUtcInstantMs(timestamp)
    return ms >= fromMs && ms < toMs
  }
  const first = clues.first_signal
  const memberFirst = clues.member_first_signal
  const memberNote = includesEvents ? memberScopeNote(clues) : null
  // 配下の最初の兆候と配下の構成変更は数えない。案内するリンクはアラームの対象で絞るので、配下のイベントは出ない（Issue #572）。
  const outsidePeriod = (first && !clueActions.find(first)?.primary.length && !canSetAnchor(first.timestamp_utc))
    || clues.config_changes?.some((change) => !isMemberChange(clues, change) && !canSetAnchor(change.last_utc))
  return (
    <section aria-label="アラームの手掛かり">
      <h4>対象: {clues.alarm_name}（{entity}）の発生 {formatIsoInTimeZone(clues.anchor_utc, timeZone)} の 1 時間前〜{end}</h4>
      {omitted.length > 0 && <p className="hint" role="note">{omitted.join('・')}の手掛かりを省きました。件数の上限を超えたため取得していません。</p>}
      {logNote && <p className="hint">{logNote}</p>}
      {eventsUnselected && <p className="hint">イベントは取得していません（調査条件の種別で選んでいません）。</p>}
      {memberNote && <p className="hint">{memberNote}</p>}
      {includesEvents && clues.member_scope && clues.member_events_truncated && !clues.member_omitted_reason && (
        <p className="hint">
          配下のイベントが多いため（{clues.member_events_total ?? '?'} 件）、スコアの高いものだけを含めています。配下の最初の兆候と件数は、含めた範囲のものです。
        </p>
      )}
      {tab === 'detection' && outsidePeriod && (
        <p className="hint">現在のタイムラインの期間外の出来事を調べるには、構成変更の「この期間と対象でタイムラインを開く」を使ってください。</p>
      )}
      {tab === 'detection' ? (
        <>
          <ClueChronology source={clues} timeZone={timeZone} hasUnjudgedClues />
          <div className="timeline-highlights__grid">
            {first ? (
              <FirstSignalCard
                first={first}
                canSetAnchor={canSetAnchor(first.timestamp_utc)}
                {...{ clueActions, timeZone, onSetAnchor }}
              />
            ) : <p className="hint">取得できた範囲を判定しましたが、最初の兆候はありません。</p>}
            {clues.member_scope && !clues.member_omitted_reason && (memberFirst ? (
              <FirstSignalCard
                first={memberFirst}
                heading="配下で最初の兆候"
                canSetAnchor={canSetAnchor(memberFirst.timestamp_utc)}
                {...{ clueActions, timeZone, onSetAnchor }}
              />
            ) : <p className="hint">配下のイベントを判定しましたが、最初の兆候はありません。</p>)}
            <ConfigChangesCard
              highlights={clues}
              anchorUtc={clues.anchor_utc}
              canSetAnchor={canSetAnchor}
              scope={{
                period: { from: clues.from_utc, to: clues.to_utc },
                conditions: clueConditions,
                target: { vcenterId: clues.vcenter_id, entityMoid: clues.entity_moid, entity: clues.entity_name },
              }}
              {...{ clueActions, timeZone, onSetAnchor }}
            />
          </div>
          {clues.member_config_changes_truncated && <p className="hint">取得範囲の上限により、配下の古い構成変更は省きました。</p>}
          <p className="hint">障害パターンと影響の大きい対象は判定していません。</p>
        </>
      ) : (
        <>
          {!eventsUnselected && <NewEventTypesCard types={clues.new_event_types} timeZone={timeZone} clueActions={clueActions} />}
          <p className="hint">初出ログと平常との比較は判定していません。</p>
        </>
      )}
    </section>
  )
}

/** 配下の対象を含めたか（Issue #573 の PR E）。ホストと VM のアラームは配下が無いので何も出さない */
function memberScopeNote(clues: IncidentTimelineAlarmClues): string | null {
  if (clues.member_omitted_reason === 'too_many_events') return '件数が多いため配下を含めていません。'
  if (clues.member_scope) {
    const included = clues.member_entity_types === 'hosts' ? '配下のホストのイベントを含みます。' : '配下のホストと VM のイベントを含みます。'
    return `${included}一覧の行はアラームの対象だけです。`
  }
  if (MEMBER_ENTITY_TYPES.has(clues.entity_type) && !clues.entity_moid) return '対象を特定できないため、配下を含めていません。'
  if (clues.entity_type === 'HostSystem' || clues.entity_type === 'VirtualMachine') return null
  return '配下を含めていません（クラスタとデータセンターのアラームだけが対象です）。'
}

const MEMBER_ENTITY_TYPES = new Set(['ClusterComputeResource', 'ComputeResource', 'Datacenter'])

/** アラームの対象ではない（配下の）構成変更。一覧と「この期間と対象でタイムラインを開く」はアラームの対象で絞る */
function isMemberChange(clues: IncidentTimelineAlarmClues, change: { entity_moid?: string | null }): boolean {
  return Boolean(clues.member_scope && clues.entity_moid && change.entity_moid) && change.entity_moid !== clues.entity_moid
}
