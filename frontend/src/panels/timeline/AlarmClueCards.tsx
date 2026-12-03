import type { AlarmClueConditions, IncidentTimelineAlarmClues } from '../../api/schemas/incidentTimelineAlarmClues'
import { formatChartAxisTick, formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { ConfigChangesCard, FirstSignalCard, NewEventTypesCard } from './TimelineHighlights'
import { omittedKindLabels } from './timelineModel'
import { alarmClueWindowEndsNow } from './useAlarmClues'

type Props = {
  clues: IncidentTimelineAlarmClues
  loadedPeriod: { from: string; to: string }
  clueConditions: AlarmClueConditions
  listedIds: ReadonlySet<string>
  timeZone: string
  onRevealItem: (id: string) => void
  onSetAnchor: (timestampUtc: string) => void
}

export function AlarmClueCards({ clues, loadedPeriod, clueConditions, listedIds, timeZone, onRevealItem, onSetAnchor }: Props) {
  const at = (iso: string) => formatChartAxisTick(parseApiUtcInstantMs(iso), timeZone, { omitMonthDay: true })
  const end = alarmClueWindowEndsNow(clues) ? `現在（取得時の ${at(clues.to_utc)}）まで` : '30 分後'
  const entity = clues.entity_name || clues.entity_moid
  const omitted = omittedKindLabels(clues.omitted_sources)
  const fromMs = parseApiUtcInstantMs(loadedPeriod.from)
  const toMs = parseApiUtcInstantMs(loadedPeriod.to)
  const canSetAnchor = (timestamp: string) => {
    const ms = parseApiUtcInstantMs(timestamp)
    return ms >= fromMs && ms < toMs
  }
  const first = clues.first_signal
  const outsidePeriod = (first && !listedIds.has(first.id) && !canSetAnchor(first.timestamp_utc))
    || clues.config_changes?.some((change) => !canSetAnchor(change.last_utc))
  return (
    <section aria-label="アラームの手掛かり">
      <h4>対象: {clues.alarm_name}（{entity}）の発生 {formatIsoInTimeZone(clues.anchor_utc, timeZone)} の 1 時間前〜{end}</h4>
      {omitted.length > 0 && <p className="hint" role="note">{omitted.join('・')}の手掛かりを省きました。</p>}
      {outsidePeriod && (
        <p className="hint">現在のタイムラインの期間外の出来事を調べるには、構成変更の「この期間と対象でタイムラインを開く」を使ってください。</p>
      )}
      <div className="timeline-highlights__grid">
        {first && (
          <FirstSignalCard
            first={first}
            canSetAnchor={canSetAnchor(first.timestamp_utc)}
            {...{ listedIds, timeZone, onRevealItem, onSetAnchor }}
          />
        )}
        {clues.new_event_types.length > 0 && <NewEventTypesCard types={clues.new_event_types} timeZone={timeZone} />}
        <ConfigChangesCard
          highlights={clues}
          anchorUtc={clues.anchor_utc}
          canSetAnchor={canSetAnchor}
          scope={{
            period: { from: clues.from_utc, to: clues.to_utc },
            conditions: clueConditions,
            target: { vcenterId: clues.vcenter_id, entityMoid: clues.entity_moid, entity: clues.entity_name },
          }}
          {...{ listedIds, timeZone, onRevealItem, onSetAnchor }}
        />
      </div>
    </section>
  )
}
