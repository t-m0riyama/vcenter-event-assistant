import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import type {
  TimelineConfigChange, TimelineDetectedPattern, TimelineDetectedPatternGroup, TimelineDetectedPatternRow,
  TimelineDetectionHistory, TimelineHighlights as Highlights, TimelineViewItem,
} from '../../api/schemas'
import type { AlarmClueConditions } from '../../api/schemas/incidentTimelineAlarmClues'
import type { TimelineNewLogPattern } from '../../api/schemas/logPatterns'
import { BaselineCards, baselineSummaryParts } from './TimelineBaselineCards'
import { TimelineConfigDiffList } from './TimelineConfigDiffList'
import { TimelineDeviceLookup } from './TimelineDeviceLookup'
import { TimelineCardIncidentButton, TimelineGroupIncidentButton } from './TimelineIncidentButtons'
import { SeverityBadge } from '../../components/badges'
import { ExplainInChatButton } from '../../components/ExplainInChatButton'
import { correlationHash } from '../../routing/correlationRange'
import { entityDetailHash } from '../../routing/entityHash'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, type TimelineConditions } from '../../routing/timelineHash'
import { logSeverityForRank } from '../logs/logSeverity'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { chronologicalClues } from './clueTimeline'
import { detectedPatternRows, patternGroupScopeLabel, summarizeDetectedPatterns } from './clueSummary'
import { ClueRowActions } from './ClueRowActions'
import { DETECTION_HISTORY_NOTE, detectionHistoryLine, memberHistoryFinder } from './detectionHistory'
import { clueFocusProps, patternGroupScope, type ClueActions, type ClueTab } from './clueLinks'
import { logScopeNote, type LogsNotCollectedReason } from './logScopeNotes'
import { RelatedEntityMark } from './RelatedEntityMark'
import { CONFIG_CHANGE_LABELS, itemTitleBesideEntity, itemTitleIncludesEntity, KIND_LABELS, LEVEL_BADGE_CLASS, LEVEL_LABELS } from './timelineLabels'

const CLUE_TABS: readonly ClueTab[] = ['detection', 'comparison']

type ClueCount = number | '未判定' | '未取得'
type ClueCounts = {
  patterns: ClueCount
  changes: ClueCount
  targets: ClueCount
  comparison: number
  comparisonIncomplete: boolean
}

type Props = {
  highlights: Highlights
  tab: ClueTab
  onChangeTab: (tab: ClueTab) => void
  noItems: boolean
  emptyNotice: ReactNode
  alarmPicker?: ReactNode
  selectedAlarmClues?: { summary: string; content: ReactNode; counts?: ClueCounts }
  patternTitles: ReadonlyMap<string, string>
  clueActions: ClueActions
  includesEvents: boolean
  onOpenTargetChanges?: () => void
  includesLogs: boolean
  includesMetrics: boolean
  logsNotCollected: LogsNotCollectedReason | null
  hasCollectedSources: boolean
  showingSaved: boolean
  /** 読み込んだ条件が対象（entity）で絞られていたか。 */
  entityFiltered: boolean
  omittedKinds: readonly string[]
  anchorUtc: string | null
  period: { from: string; to: string }
  timeZone: string
  onFilterEntity: (entityName: string, vcenterId: string | null | undefined, entityMoid?: string | null) => void
  onSetAnchor: (timestampUtc: string) => void
}

function firstSignalLabel(item: TimelineViewItem): string {
  // ログの行はタイトルが「ホストの表記 ログの種類」で、対象名が表記と同じなら重なる。重ねて出さない
  if (itemTitleIncludesEntity(item)) return item.title
  return [item.entity_name, itemTitleBesideEntity(item)].filter(Boolean).join(' / ')
}

const CHRONOLOGY_LABELS = { signal: '最初の兆候', pattern: '障害パターン', change: '構成変更' }

export function ClueChronology({ source, timeZone, hasUnjudgedClues }: {
  source: Parameters<typeof chronologicalClues>[0]
    & Partial<Pick<Highlights, 'detected_patterns_total' | 'detected_pattern_rows_total' | 'config_changes_total' | 'config_changes_truncated'>>
  timeZone: string
  hasUnjudgedClues: boolean
}) {
  const headingId = useId()
  const clues = chronologicalClues(source)
  // カードと同じく、まとまりを 1 件と数える（Issue #573 の PR D）。行の項目が無い古い結果では今の検知で数える。
  const hiddenPatterns = source.detected_pattern_rows != null
    ? (source.detected_pattern_rows_total ?? 0) - source.detected_pattern_rows.length
    : (source.detected_patterns_total ?? 0) - (source.detected_patterns?.length ?? 0)
  // 構成変更の総数は、表示上限を適用する前のグループ数。
  const hiddenChanges = (source.config_changes_total ?? 0) - (source.config_changes?.length ?? 0)
  const hasOmittedClues = hiddenPatterns > 0 || hiddenChanges > 0 || source.config_changes_truncated
  return (
    <details className="timeline-highlights__card timeline-highlights__chronology">
      <summary id={headingId}>
        手掛かりを時刻の順に並べる <span className="hint">原因は判定していません</span>
      </summary>
      {clues.length > 0 ? (
        <ol aria-labelledby={headingId}>
          {clues.map(({ kind, title, target, timeMs, related }, index) => {
            const iso = timeMs === null ? null : new Date(timeMs).toISOString()
            return (
              <li key={index}>
                <span className="timeline-highlights__meta">
                  {iso ? <time dateTime={iso}>{formatIsoInTimeZone(iso, timeZone)}</time> : '時刻の記録なし'}
                  {'・'}{CHRONOLOGY_LABELS[kind]}
                </span>
                <span>
                  {title}{target && `（${target}）`}
                  {/* 最初の兆候が関連する対象としての一致なら、カードと同じ印を付ける（Issue #572） */}
                  {related && <>{' '}<RelatedEntityMark item={{ entity_match: 'related' }} /></>}
                </span>
              </li>
            )
          })}
        </ol>
      ) : (
        <p className="hint">{hasUnjudgedClues || hasOmittedClues
          ? '並べられる手掛かりはありません。未判定の項目があります。'
          : 'この範囲に並べる手掛かりはありません。'}</p>
      )}
      {hasOmittedClues && (
        <div className="hint">
          <p>取得・表示の上限により、時刻順に並べられない手掛かりがあります。</p>
          {hiddenPatterns > 0 && (
            <p>障害パターンはほかに {hiddenPatterns} 件あります。</p>
          )}
          {hiddenChanges > 0 && <p>構成変更はほかに {hiddenChanges} 件あります。</p>}
          {source.config_changes_truncated && <p>取得範囲の上限により、古い構成変更は省きました。</p>}
        </div>
      )}
    </details>
  )
}

export function FirstSignalCard({ first, clueActions, timeZone, onSetAnchor, canSetAnchor = true, heading = '最初の兆候' }: {
  first: TimelineViewItem
  onSetAnchor?: Props['onSetAnchor']
  canSetAnchor?: boolean
  heading?: string
} & Pick<Props, 'clueActions' | 'timeZone'>) {
  const label = firstSignalLabel(first)
  const link = clueActions.find(first)
  return (
    <div className="timeline-highlights__card" role="group" {...clueFocusProps(link)}>
      <h4>{heading}</h4>
      <p>
        {formatIsoInTimeZone(first.timestamp_utc, timeZone)}{' '}
        <span className={LEVEL_BADGE_CLASS[first.level]}>{LEVEL_LABELS[first.level]}</span>{' '}
        <span className="timeline-highlights__kind">{KIND_LABELS[first.kind]}</span>{' '}
        <RelatedEntityMark item={first} />
      </p>
      <p>{label}</p>
      <div className="timeline-highlights__actions">
        <ClueRowActions link={link} highlight={clueActions.highlight} />
        {!link?.primary.length && onSetAnchor && canSetAnchor && (
          <button type="button" className="btn btn--gray timeline-highlights__link" onClick={() => onSetAnchor(first.timestamp_utc)}>
            ここを起点にする
          </button>
        )}
      </div>
    </div>
  )
}

/** アラームの手掛かりで配下を含めたときの、種別の配下の件数（Issue #573 の PR E）。配下の無い種別とタイムライン本体は出さない */
function memberCountLabel(type: Highlights['new_event_types'][number]): string | null {
  if (!type.member_count) return null
  return type.member_count === type.count ? '配下のイベントだけ' : `うち配下 ${type.member_count} 件`
}

export function NewEventTypesCard({ types, timeZone, clueActions }: {
  types: Highlights['new_event_types']
  timeZone: string
  clueActions: ClueActions
}) {
  return (
    <div className="timeline-highlights__card">
      <h4>初めて出たイベント種別</h4>
      {types.length === 0 ? <p>判定しましたが、この期間に初出のイベント種別はありません。</p> : (
        <ul>
          {types.map((type) => {
            const link = clueActions.find(type)
            return (
              <li key={type.event_type} {...clueFocusProps(link)}>
                <span className="timeline-highlights__type">{type.event_type}</span>{' '}
                <span className="timeline-highlights__meta">
                  {type.count} 件・最大スコア {type.max_score}・最初 {formatIsoInTimeZone(type.first_seen_utc, timeZone)}
                  {memberCountLabel(type) && <>・{memberCountLabel(type)}</>}
                </span>
                <div className="timeline-highlights__actions">
                  <ClueRowActions link={link} highlight={clueActions.highlight} />
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

function DetectedPatternItem({ pattern, history = pattern.history, timeZone, onSetAnchor, clueActions, showingSaved }: {
  pattern: TimelineDetectedPattern
  /** 過去の回数。まとまりのメンバーは自分の history を持たないので、上位の検知から引いた値を渡す（Issue #574）。 */
  history?: TimelineDetectionHistory | null
  timeZone: string
  onSetAnchor: Props['onSetAnchor']
  clueActions: ClueActions
  /** 保存した結果を表示中か。過去の回数に「保存した時点の値」と添え、解説の下書きにも伝える。 */
  showingSaved: boolean
}) {
  const id = useId()
  const titleId = `${id}-title`
  const entityId = `${id}-entity`
  const deviceId = `${id}-device`
  const timeId = `${id}-time`
  const sameTime = parseApiUtcInstantMs(pattern.first_utc) === parseApiUtcInstantMs(pattern.last_utc)
  const firstTime = formatIsoInTimeZone(pattern.first_utc, timeZone)
  const time = sameTime ? firstTime : `${firstTime} ～ ${formatIsoInTimeZone(pattern.last_utc, timeZone)}`
  const entity = pattern.entity_name || pattern.entity_moid
  const eventCount = `${pattern.event_count} 件`
  const firstEventId = pattern.event_ids[0]
  let deviceLabel: string | null = null
  if (pattern.subject === 'device') {
    deviceLabel = pattern.device_id
      ? `デバイス ${pattern.device_id}`
      : 'デバイスを特定できません'
    if (!pattern.device_id && firstEventId !== undefined) {
      deviceLabel += `（イベント ID ${firstEventId}）`
    }
  }
  const descriptionIds = deviceLabel ? `${titleId} ${entityId} ${deviceId} ${timeId}` : `${titleId} ${entityId}`
  const selectionSummary = deviceLabel ? [
    entity, pattern.vcenter_name, deviceLabel, time, eventCount,
    pattern.device_id && firstEventId !== undefined ? `先頭イベント ID ${firstEventId}` : undefined,
  ].filter(Boolean).join('・') : undefined
  const link = clueActions.find(pattern)
  const historyLine = detectionHistoryLine(history, { timeZone, saved: showingSaved })
  // 対象の詳細の「過去の障害パターンの検知」を、このパターンで絞って開く（Issue #574 の PR C2）
  const historyHref = pattern.vcenter_id && pattern.entity_moid
    ? entityDetailHash({ vcenterId: pattern.vcenter_id, moid: pattern.entity_moid, pattern: pattern.pattern_id })
    : null

  return (
    <li {...clueFocusProps(link)}>
      <p>
        <strong id={titleId}>{pattern.title}</strong>{' '}
        <span className={LEVEL_BADGE_CLASS[pattern.level]}>{LEVEL_LABELS[pattern.level]}</span>
      </p>
      <p className="timeline-highlights__meta">
        <span id={entityId}>{entity}</span>
        {pattern.vcenter_name ? <>・<span>{pattern.vcenter_name}</span></> : null}
        ・<span>{eventCount}</span>
      </p>
      {historyLine && (
        <p className="timeline-highlights__meta">
          {/* 回数の行そのものを一覧への入口にする（行を増やさない）。名前にはホスト名を足し、並んだ同じ文を見分ける */}
          {historyHref ? (
            <a href={historyHref} title={historyLine.detail} aria-label={`${historyLine.text}（${entity} の過去の検知の一覧を開く）`}>
              {historyLine.text}
            </a>
          ) : <span title={historyLine.detail}>{historyLine.text}</span>}
        </p>
      )}
      {deviceLabel && <p className="timeline-highlights__meta" id={deviceId}>{deviceLabel}</p>}
      <p className="timeline-highlights__meta" id={timeId}>{time}</p>
      <details>
        <summary aria-describedby={descriptionIds}>説明</summary>
        <p className="timeline-highlights__meta">{pattern.description}</p>
        {historyLine && <p className="timeline-highlights__meta">{`${historyLine.detail}${DETECTION_HISTORY_NOTE}`}</p>}
      </details>
      {pattern.subject === 'device' && pattern.device_id && (
        <TimelineDeviceLookup
          vcenterId={pattern.vcenter_id}
          deviceId={pattern.device_id}
          at={pattern.first_utc}
          hostMoid={!pattern.entity_type || pattern.entity_type === 'HostSystem' ? pattern.entity_moid : null}
          timeZone={timeZone}
          describedBy={descriptionIds}
        />
      )}
      <div className="timeline-highlights__actions">
        <ClueRowActions link={link} highlight={clueActions.highlight} />
        <button
          type="button"
          className="btn btn--gray timeline-highlights__link"
          aria-describedby={descriptionIds}
          onClick={() => onSetAnchor(pattern.first_utc)}
        >
          ここを起点にする
        </button>
        <TimelineCardIncidentButton
          card={pattern}
          describedBy={deviceLabel ? descriptionIds : undefined}
          selectionSummary={selectionSummary}
        />
        {/* パターン名・対象・検知の期間だけを渡す（説明文は入れない。Issue #557） */}
        <ExplainInChatButton
          className="btn btn--gray timeline-highlights__link"
          describedBy={descriptionIds}
          subject={{
            kind: '障害パターン',
            typeName: pattern.title,
            // カードは名前が無ければ moid を出すが、moid は下書きに入れない
            entityName: pattern.entity_name,
            at: pattern.first_utc,
            endAt: pattern.last_utc,
            vcenterId: pattern.vcenter_id,
            fromSavedSnapshot: showingSaved,
          }}
          timeZone={timeZone}
        />
      </div>
    </li>
  )
}

/**
 * まとまりの開閉の状態と React の key に使う鍵（Issue #573 の計画書 3.7）。group_id は first_utc で変わるので使わない。
 * 連鎖の上限で同じ対象のまとまりが 2 つ以上に分かれたときに見分けるため、同じ対象の中での first_utc の古い順の番号を添える。
 */
function patternGroupKeys(rows: readonly TimelineDetectedPatternRow[]): Map<TimelineDetectedPatternGroup, string> {
  const byScope = new Map<string, TimelineDetectedPatternGroup[]>()
  for (const row of rows) {
    if (row.kind !== 'group') continue
    const scopeKey = JSON.stringify(patternGroupScope(row.group))
    const groups = byScope.get(scopeKey)
    if (groups) groups.push(row.group)
    else byScope.set(scopeKey, [row.group])
  }
  const keys = new Map<TimelineDetectedPatternGroup, string>()
  for (const [scopeKey, groups] of byScope) {
    const ordered = [...groups].sort((a, b) => parseApiUtcInstantMs(a.first_utc) - parseApiUtcInstantMs(b.first_utc))
    ordered.forEach((group, index) => keys.set(group, `${scopeKey}#${index}`))
  }
  return keys
}

/**
 * クラスタでまとめたときの、所属を決めた観測の時刻（PR B2）。デバイスのまとまりと B1 の形の応答では null。
 * `quiet` は観測に問題が無いとき（`ok`）で、カードの外には出さず「説明」の中に置く。
 */
function relationsObservedLabel(
  group: TimelineDetectedPatternGroup, timeZone: string,
): { text: string; quiet: boolean } | null {
  const status = group.relations_status
  if (group.scope.kind !== 'cluster' || !status) return null
  if (!group.relations_observed_at) return { text: 'クラスタの所属: 保持期間の境目のため観測の時刻が分かりません', quiet: false }
  const time = formatIsoInTimeZone(group.relations_observed_at, timeZone)
  const label = `クラスタの所属: ${time} の観測による`
  if ((group.relations_unobserved_hosts ?? 0) > 0) {
    return { text: `${label}（一部のホストは保持期間の境目のため観測の時刻が分かりません）`, quiet: false }
  }
  if (status === 'ok') return { text: label, quiet: true }
  if (status === 'stale') return { text: `${label}（観測の間が空いているため、所属が変わっていた可能性があります）`, quiet: false }
  // 知らない状態は、所属を断定する文にしない。
  return { text: `クラスタの所属: ${time} の観測（観測の状態は不明です）`, quiet: false }
}

/** 全メンバーがマウントしていたデータストア。原因と読まれないよう、必ず「候補」と書く（計画書 8 章の 4）。 */
function candidateDatastoresLabel(group: TimelineDetectedPatternGroup): string | null {
  const candidates = group.candidate_datastores
  if (!candidates) return null
  if (candidates.total === 0) return '候補のデータストア: 全ホストに共通するものはありません'
  if (candidates.items.length === 0) {
    return `候補のデータストア: 全ホストがマウントするものが ${candidates.total} 件（4 件以上のため名前は出しません）`
  }
  return `候補のデータストア（全ホストがマウント。原因とは限りません）: ${candidates.items.map((ds) => ds.name).join('、')}`
}

/** デバイスのまとまりで、対応の表から分かった、このデバイスを載せていたデータストア（PR G）。画面にだけ出す。 */
function deviceDatastoresLabel(group: TimelineDetectedPatternGroup): { text: string; stale: boolean } | null {
  const found = group.device_datastores
  if (group.scope.kind !== 'device' || !found || found.items.length === 0) return null
  const rest = found.total - found.items.length
  const names = found.items.map((ds) => ds.name)
  if (rest > 0) names.push(`ほか ${rest} 件`)
  return {
    text: `検知の時点の記録で、このデバイスに載っていたデータストア（名前は今のもの）: ${names.join('、')}`,
    stale: found.stale,
  }
}

function DetectedPatternGroupItem({ group, memberHistory, open, onToggle, timeZone, onSetAnchor, clueActions, showingSaved }: {
  group: TimelineDetectedPatternGroup
  /** メンバーの過去の回数を、上位の検知の一覧から引く（引けなければ null）。 */
  memberHistory: (member: TimelineDetectedPattern) => TimelineDetectionHistory | null
  open: boolean
  onToggle: (open: boolean) => void
  timeZone: string
  onSetAnchor: Props['onSetAnchor']
  clueActions: ClueActions
  showingSaved: boolean
}) {
  const id = useId()
  const titleId = `${id}-title`
  const scopeId = `${id}-scope`
  const timeId = `${id}-time`
  const sameTime = parseApiUtcInstantMs(group.first_utc) === parseApiUtcInstantMs(group.last_utc)
  const firstTime = formatIsoInTimeZone(group.first_utc, timeZone)
  const time = sameTime ? firstTime : `${firstTime} ～ ${formatIsoInTimeZone(group.last_utc, timeZone)}`
  // 連鎖の上限で同じ対象のまとまりが 2 つに分かれても見分けられるよう、期間（最初の時刻から）も添える。
  const describedBy = `${titleId} ${scopeId} ${timeId}`
  const observed = relationsObservedLabel(group, timeZone)
  const candidates = candidateDatastoresLabel(group)
  const onDevice = deviceDatastoresLabel(group)
  const link = clueActions.find(group)
  const scopeLabel = patternGroupScopeLabel(group)
  const historyLine = detectionHistoryLine(group.history, { timeZone, group: true, saved: showingSaved })
  const membersCut = group.members_total > group.members.length
  // 強調と追加が全ホストに及ばないとき（メンバーの上限・一覧の表示件数の上限）。畳んだままでは短い印だけを出し、説明は開いた中に置く。
  const partial = membersCut || Boolean(link?.missingAtLimit)
  // 読み上げの補足。メンバーが切れていれば強調と追加の両方、一覧の上限だけなら強調だけが一部になる。
  const partialNote = membersCut
    ? '（強調と追加の対象はホストの一部。ホストごとの検知に説明があります）'
    : '（一覧の表示件数の上限により、強調できる行は一部。ホストごとの検知に説明があります）'
  return (
    <li className="timeline-highlights__pattern-group" {...clueFocusProps(link)}>
      <div role="group" aria-labelledby={describedBy}>
        <p>
          <strong id={titleId}>{group.title}</strong>{' '}
          <span className={LEVEL_BADGE_CLASS[group.level]}>{LEVEL_LABELS[group.level]}</span>
        </p>
        <p className="timeline-highlights__meta">
          <span id={scopeId}>{scopeLabel}</span>
          {partial ? (
            <>
              {' '}
              <span className="timeline-row__kind">
                一部<span className="visually-hidden">{partialNote}</span>
              </span>
            </>
          ) : null}
          {group.vcenter_name ? <>・<span>{group.vcenter_name}</span></> : null}
          ・<span>{`${group.event_count} 件`}</span>
        </p>
        {historyLine && <p className="timeline-highlights__meta" title={historyLine.detail}>{historyLine.text}</p>}
        <p className="timeline-highlights__meta" id={timeId}>{time}</p>
        {observed && !observed.quiet ? <p className="timeline-highlights__meta">{observed.text}</p> : null}
        {candidates ? <p className="timeline-highlights__meta">{candidates}</p> : null}
        {onDevice ? <p className="timeline-highlights__meta">{onDevice.text}</p> : null}
        {onDevice?.stale ? (
          <p className="timeline-highlights__meta">対応の記録が止まっていたため、古い可能性があります</p>
        ) : null}
        <details>
          <summary aria-describedby={describedBy}>説明</summary>
          <p className="timeline-highlights__meta">{group.description}</p>
          {observed?.quiet ? <p className="timeline-highlights__meta">{observed.text}</p> : null}
          {historyLine && (
            <p className="timeline-highlights__meta">
              {`${historyLine.detail}${DETECTION_HISTORY_NOTE}まとまりの回数は、2 台以上のまとまりとして記録された回数です。ホストごとの回数は「ホストごとの検知」に出します（上位の検知に入ったホストだけ）。`}
            </p>
          )}
        </details>
        {/* 見出しの操作は 2 つだけにし、畳んだ高さを抑える（Issue #573 の PR D）。一覧の強調は「ホストごとの検知」の中に置く。 */}
        <div className="timeline-highlights__actions">
          <button
            type="button"
            className="btn btn--gray timeline-highlights__link"
            aria-describedby={describedBy}
            onClick={() => onSetAnchor(group.first_utc)}
          >
            ここを起点にする
          </button>
          <TimelineGroupIncidentButton
            group={group}
            describedBy={describedBy}
            selectionSummary={[scopeLabel, group.vcenter_name, time, `${group.event_count} 件`].filter(Boolean).join('・')}
          />
        </div>
        <details
          className="timeline-highlights__pattern-members"
          open={open}
          onToggle={(event) => onToggle(event.currentTarget.open)}
        >
          <summary aria-describedby={describedBy}>ホストごとの検知（{group.members_total} 件）</summary>
          {link && (link.primary.length > 0 || link.missingAtLimit) ? (
            <div className="timeline-highlights__actions">
              <ClueRowActions link={link} highlight={clueActions.highlight} withRelated={false} />
            </div>
          ) : null}
          {/* 応答のメンバーは上限（50 件）で切れる。見出しの強調と追加が全ホストに及ばないことを書く。 */}
          {membersCut ? (
            <p className="hint">
              {`強調と追加は、ホストごとの検知 ${group.members_total} 件のうち先頭の ${group.members.length} 件が対象です`}
            </p>
          ) : null}
          <ul>
            {group.members.map((member) => (
              <DetectedPatternItem
                key={JSON.stringify([member.entity_moid, member.device_id, member.first_utc, member.event_ids[0] ?? member.last_utc])}
                pattern={member}
                history={memberHistory(member)}
                clueActions={clueActions}
                timeZone={timeZone}
                onSetAnchor={onSetAnchor}
                showingSaved={showingSaved}
              />
            ))}
          </ul>
          {group.members_total > group.members.length && (
            <p className="hint">全 {group.members_total} 件のうち {group.members.length} 件を表示しています</p>
          )}
        </details>
      </div>
    </li>
  )
}

function ConfigChangeItem({ change, clueActions, timeZone, onFilterEntity, onSetAnchor, canSetAnchor = true }: {
  change: TimelineConfigChange
  canSetAnchor?: boolean
  onFilterEntity?: Props['onFilterEntity']
} & Pick<Props, 'clueActions' | 'timeZone' | 'onSetAnchor'>) {
  const target = change.entity_name || change.entity_moid
  const vcenter = change.vcenter_name || change.vcenter_id
  const sameTime = parseApiUtcInstantMs(change.first_utc) === parseApiUtcInstantMs(change.last_utc)
  const lastTime = formatIsoInTimeZone(change.last_utc, timeZone)
  const time = sameTime ? lastTime : `${formatIsoInTimeZone(change.first_utc, timeZone)} ～ ${lastTime}`
  const users = change.user_names.join('、')
  const context = [change.label, target, vcenter, users, time].filter(Boolean).join('・')
  const link = clueActions.find(change)
  const filterMoid = change.vcenter_id ? change.entity_moid : null

  return (
    <li {...clueFocusProps(link)}>
      <p><strong>{change.label}</strong></p>
      <p className="timeline-highlights__meta">
        {[target, vcenter, `${change.event_count} 件`].filter(Boolean).join('・')}
      </p>
      {users ? (
        <p className="timeline-highlights__meta">利用者 {users}</p>
      ) : null}
      <p className="timeline-highlights__meta">{time}</p>
      {change.diffs?.length ? (
        <div className="timeline-highlights__config-diffs">
          <TimelineConfigDiffList
            items={change.diffs}
            timeZone={timeZone}
            firstSuccessAt={change.diffs_first_success_at}
            showTargets={change.diffs_multiple_targets}
          />
          {change.diffs_total > change.diffs.length && (
            <p className="hint">
              <span>ほか {change.diffs_total - change.diffs.length} 件</span>
              {'。対象で絞ると「構成の差分」の欄で全件を確認できます。'}
            </p>
          )}
        </div>
      ) : null}
      <div className="timeline-highlights__actions">
        <TimelineCardIncidentButton card={change} />
        {canSetAnchor && (
          <button
            type="button"
            className="btn btn--gray timeline-highlights__link"
            aria-label={`ここを起点にする（${context}）`}
            onClick={() => onSetAnchor(change.last_utc)}
          >
            ここを起点にする
          </button>
        )}
        {onFilterEntity && (change.entity_name || filterMoid) ? (
          <button
            type="button"
            className="btn btn--gray timeline-highlights__link"
            aria-label={`この対象で絞る（${context}）`}
            onClick={() => onFilterEntity(change.entity_name ?? '', change.vcenter_id, filterMoid)}
          >
            この対象で絞る
          </button>
        ) : null}
        <ClueRowActions link={link} highlight={clueActions.highlight} description={context} />
      </div>
    </li>
  )
}

export function ConfigChangesCard({ highlights, anchorUtc, showingSaved = false, scope, canSetAnchor, ...actions }: Pick<Props,
  'anchorUtc' | 'clueActions' | 'timeZone' | 'onSetAnchor'
> & {
  highlights: Pick<Highlights, 'config_changes' | 'config_change_counts' | 'config_changes_total' | 'config_changes_truncated'>
  showingSaved?: boolean
  scope?: {
    period: Props['period']
    target: Pick<TimelineConditions, 'vcenterId' | 'entityMoid' | 'entity'>
    conditions: AlarmClueConditions
  }
  onFilterEntity?: Props['onFilterEntity']
  canSetAnchor?: (at: string) => boolean
}) {
  const headingId = useId()
  const changes = highlights.config_changes
  const counts = highlights.config_change_counts
  const href = scope && buildTimelineHash({
    ...DEFAULT_TIMELINE_CONDITIONS,
    range: { mode: 'fixed', ...scope.period },
    anchor: anchorUtc,
    ...scope.target,
    minScore: scope.conditions.min_score ?? DEFAULT_TIMELINE_CONDITIONS.minScore,
    sources: scope.conditions.sources ?? DEFAULT_TIMELINE_CONDITIONS.sources,
    cpuThresholdPct: scope.conditions.metric_threshold_cpu_pct ?? DEFAULT_TIMELINE_CONDITIONS.cpuThresholdPct,
    memoryThresholdPct: scope.conditions.metric_threshold_memory_pct ?? DEFAULT_TIMELINE_CONDITIONS.memoryThresholdPct,
  })
  const countedKinds = [
    ...Array.from(CONFIG_CHANGE_LABELS.keys()).filter((kind) => Object.hasOwn(counts, kind)),
    ...Object.keys(counts).filter((kind) => !CONFIG_CHANGE_LABELS.has(kind)),
  ]
  return (
    <section className="timeline-highlights__card timeline-highlights__grouped" aria-labelledby={headingId}>
      <h4 id={headingId}>構成変更</h4>
      {href && <p><a href={href}>この期間と対象でタイムラインを開く</a></p>}
      {showingSaved && <p className="hint">スナップショットの保存時点の構成変更</p>}
      {countedKinds.length > 0 ? (
        <p className="timeline-highlights__meta">
          {countedKinds.map((kind) => `${CONFIG_CHANGE_LABELS.get(kind) ?? kind} ${counts[kind]} 件`).join('・')}
        </p>
      ) : null}
      {changes == null ? (
        <p>判定していません</p>
      ) : changes.length === 0 ? (
        <p>{scope ? '発生までに構成変更はありません' : anchorUtc ? '起点までに構成変更はありません' : 'この期間に構成変更はありません'}（判定済み）</p>
      ) : (
        <ul>
          {changes.map((change) => (
            <ConfigChangeItem
              key={JSON.stringify([change.kind, change.vcenter_id, change.event_ids[0]])}
              change={change}
              canSetAnchor={canSetAnchor?.(change.last_utc)}
              {...actions}
            />
          ))}
        </ul>
      )}
      {changes && highlights.config_changes_total > changes.length ? (
        <p className="hint">全 {highlights.config_changes_total} 件のうち、新しい {changes.length} 件を表示しています</p>
      ) : null}
      {highlights.config_changes_truncated ? <p className="hint">古い構成変更は省きました</p> : null}
    </section>
  )
}

function NewLogPatternItem({ pattern, period, timeZone, onSetAnchor }: {
  pattern: TimelineNewLogPattern
} & Pick<Props, 'period' | 'timeZone' | 'onSetAnchor'>) {
  const descriptionId = useId()
  const href = correlationHash('logs', { ...period, vcenterId: pattern.vcenter_id, patternKey: pattern.pattern_key })
  return (
    <li>
      <p><strong id={descriptionId}>{pattern.template}</strong>{' '}
        {/* ログ一覧と同じ尺度の重大度。1 段下げた行のレベルと取り違えないよう、見出しを付ける（Issue #550）。 */}
        <span className="timeline-highlights__severity">
          重大度 <SeverityBadge severity={logSeverityForRank(pattern.max_severity_rank)} />
        </span>
      </p>
      <p className="timeline-highlights__meta">
        {[pattern.log_kind, pattern.hosts.join('、'), pattern.vcenter_name || pattern.vcenter_id, `${pattern.count} 件`]
          .filter(Boolean).join('・')}
      </p>
      <p className="timeline-highlights__meta">最初 {formatIsoInTimeZone(pattern.first_utc, timeZone)}</p>
      <div className="timeline-highlights__actions">
        <button
          type="button"
          className="btn btn--gray timeline-highlights__link"
          aria-describedby={descriptionId}
          onClick={() => onSetAnchor(pattern.first_utc)}
        >
          ここを起点にする
        </button>
        <a className="btn btn--gray timeline-highlights__link" href={href} aria-describedby={descriptionId}>ログで開く</a>
      </div>
    </li>
  )
}

function NewLogPatternsCard({ highlights, period, timeZone, onSetAnchor }: Pick<Props,
  'highlights' | 'period' | 'timeZone' | 'onSetAnchor'
>) {
  const headingId = useId()
  const patterns = highlights.new_log_patterns
  const warmingUp = highlights.log_patterns_warming_up
  const warmingUpTotal = highlights.log_patterns_warming_up_total
  const remainingPatterns = highlights.new_log_patterns_total - (patterns?.length ?? 0)
  const remainingWarmups = warmingUpTotal - warmingUp.length
  return (
    <section className="timeline-highlights__card timeline-highlights__grouped" aria-labelledby={headingId}>
      <h4 id={headingId}>初めて警告以上で出たログの型</h4>
      {highlights.log_patterns_backfill_pending ? (
        <p>ログの型を埋め戻し中のため判定していません</p>
      ) : patterns === null ? (
        <p>判定していません</p>
      ) : patterns.length === 0 ? (
        <p>{warmingUpTotal > 0 || highlights.new_log_patterns_out_of_retention
          ? '判定できた範囲に該当する型はありません'
          : 'この期間に該当する型はありません（判定済み）'}</p>
      ) : (
        <>
          <ul>
            {patterns.map((pattern) => (
              <NewLogPatternItem
                key={JSON.stringify([pattern.vcenter_id, pattern.pattern_key])}
                pattern={pattern}
                period={period}
                timeZone={timeZone}
                onSetAnchor={onSetAnchor}
              />
            ))}
          </ul>
          {remainingPatterns > 0 && <p className="hint">ほかに {remainingPatterns} 件</p>}
        </>
      )}
      {warmingUpTotal > 0 && (
        <>
          <p className="hint">慣らし期間中のため判定していない出どころが {warmingUpTotal} 件あります。</p>
          <ul className="timeline-highlights__meta">
            {warmingUp.map((entry) => (
              <li key={JSON.stringify([entry.vcenter_id, entry.source_id, entry.host, entry.log_kind])}>
                {[
                  entry.host || entry.source_id,
                  entry.vcenter_name || entry.vcenter_id,
                  entry.log_kind,
                  entry.warmup_ends_at ? `終了 ${formatIsoInTimeZone(entry.warmup_ends_at, timeZone)}` : '慣らしの開始時刻の記録なし',
                ].filter(Boolean).join('・')}
              </li>
            ))}
          </ul>
          {remainingWarmups > 0 && <p className="hint">ほかに {remainingWarmups} 件</p>}
        </>
      )}
      {highlights.new_log_patterns_out_of_retention && (
        <p className="hint">期間の開始がログの保持期間より前のため、削除済みのログの型は表示されないことがあります。</p>
      )}
    </section>
  )
}

function resultCount(items: readonly unknown[] | null | undefined, total: number): number {
  return items == null ? 0 : Math.max(items.length, total)
}

export function TimelineHighlights({
  highlights: resultHighlights, patternTitles, clueActions, includesEvents, onOpenTargetChanges, includesLogs, logsNotCollected,
  includesMetrics, hasCollectedSources, showingSaved, entityFiltered, omittedKinds,
  anchorUtc, period, timeZone, onFilterEntity, onSetAnchor, noItems, emptyNotice, alarmPicker, selectedAlarmClues, tab, onChangeTab,
}: Props) {
  const headingId = useId()
  const tabId = useId()
  const tabButtons = useRef<(HTMLButtonElement | null)[]>([])
  // まとまりの「ホストごとの検知」の開閉。タブの切り替えで中身が外れても、更新で group_id が変わっても保つ。
  const [openGroups, setOpenGroups] = useState<ReadonlySet<string>>(() => new Set())
  // ログを集計していない結果では、ログ関連の集計に返った空配列を判定済みの 0 件として扱えない。
  const highlights = logsNotCollected ? {
    ...resultHighlights,
    new_log_patterns: null,
    log_patterns_backfill_pending: false,
    log_patterns_warming_up_total: 0,
    new_log_patterns_out_of_retention: false,
    unusual_log_hosts: null,
  } : resultHighlights
  const first = highlights.first_signal ?? null
  const top = highlights.top_entities
  const fresh = highlights.new_event_types
  // まとまりを 1 行とした一覧（Issue #573）。行の項目が無い古い結果では、今の検知を 1 件ずつの行にする。
  const { rows: patternRows } = detectedPatternRows(highlights)
  const groupKeys = patternGroupKeys(patternRows)
  const memberHistory = memberHistoryFinder(highlights.detected_patterns)
  const omitted = highlights.omitted_patterns
  const {
    total: patternTotal, count: patternCount, evaluated: patternsEvaluated, noSavedRecord: noSavedPatterns,
  } = summarizeDetectedPatterns(highlights, { includesEvents, showingSaved })
  const remaining = patternTotal - patternRows.length
  const toggleGroup = (key: string, open: boolean) => setOpenGroups((current) => {
    if (current.has(key) === open) return current
    const next = new Set(current)
    if (open) next.add(key)
    else next.delete(key)
    return next
  })
  const showLogPatterns = !logsNotCollected
    && (includesLogs || highlights.log_patterns_backfill_pending || highlights.new_log_patterns !== null)
  const showConfigChanges = includesEvents && !onOpenTargetChanges
  const showBaseline = highlights.baseline_status != null || showingSaved
  const showGrouped = patternRows.length > 0 || showConfigChanges || showLogPatterns || showBaseline
  const showEmptyNotice = noItems || (!showGrouped && !onOpenTargetChanges && !first && top.length === 0 && fresh.length === 0 && omitted.length === 0)
  const logPatternsEvaluated = !highlights.log_patterns_backfill_pending && highlights.new_log_patterns !== null
  const logPatternTotal = logPatternsEvaluated ? resultCount(highlights.new_log_patterns, highlights.new_log_patterns_total) : 0
  // 比較の対象外は undefined、対象だけど判定できなかった種別は null で表す。
  const baselineCounts = [
    { selected: includesEvents, items: highlights.unusual_event_types, total: highlights.unusual_event_types_total },
    {
      selected: includesMetrics,
      items: highlights.unusual_metrics_omitted ? null : highlights.unusual_metrics,
      total: highlights.unusual_metrics_total,
    },
    { selected: includesLogs, items: highlights.unusual_log_hosts, total: highlights.unusual_log_hosts_total },
  ].map(({ selected, items, total }) =>
    highlights.baseline_status === 'ok' && items != null ? resultCount(items, total) : selected ? null : undefined,
  )
  const comparisonCounts = [
    includesEvents || fresh.length > 0 ? fresh.length : undefined,
    logPatternsEvaluated ? logPatternTotal : includesLogs || showLogPatterns ? null : undefined,
    ...baselineCounts,
  ]
  const comparisonIncomplete = comparisonCounts.includes(null) || comparisonCounts.every((count) => count === undefined)
    || highlights.log_patterns_warming_up_total > 0 || highlights.new_log_patterns_out_of_retention
  const changesCount = highlights.config_changes == null
    ? includesEvents ? '未判定' : '未取得'
    : resultCount(highlights.config_changes, highlights.config_changes_total)
  const counts = selectedAlarmClues ? selectedAlarmClues.counts : {
    patterns: patternCount,
    changes: changesCount,
    targets: top.length > 0 || hasCollectedSources ? top.length : '未取得',
    comparison: comparisonCounts.reduce<number>((total, count) => total + (count ?? 0), 0),
    comparisonIncomplete,
  } satisfies ClueCounts
  const detectionCount = counts && (counts.patterns === '未判定' && counts.changes === '未判定' && counts.targets === '未判定'
    ? '未判定'
    : `障害 ${counts.patterns}・変更 ${counts.changes}・対象 ${counts.targets}`)
  const comparisonCount = counts && (counts.comparisonIncomplete
    ? counts.comparison === 0 ? '未判定' : `${counts.comparison} 件・一部未判定`
    : `${counts.comparison} 件`)
  const tabLabels = [
    { title: '検知と変更', detail: detectionCount },
    { title: '初出と平常比較', detail: comparisonCount },
  ]
  const moveTab = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number
    switch (event.key) {
      case 'ArrowLeft':
        next = (index - 1 + CLUE_TABS.length) % CLUE_TABS.length
        break
      case 'ArrowRight':
        next = (index + 1) % CLUE_TABS.length
        break
      case 'Home':
        next = 0
        break
      case 'End':
        next = CLUE_TABS.length - 1
        break
      default:
        return
    }
    event.preventDefault()
    onChangeTab(CLUE_TABS[next])
    tabButtons.current[next]?.focus()
  }
  const eventsUnselectedText = 'イベントは取得していません（調査条件の種別で選んでいません）。'
  const summary = [
    (patternTotal > 0 || patternsEvaluated) && `障害パターン ${patternTotal} 件`,
    noSavedPatterns && '障害パターンの検知記録なし',
    omitted.length > 0 && `障害パターン ${omitted.length} 種類の判定を省略`,
    (includesEvents || fresh.length > 0) && `初出イベント ${fresh.length} 種類`,
    logPatternsEvaluated && `初出ログ ${logPatternTotal} 種類`,
    showLogPatterns && !logPatternsEvaluated && '初出ログは未判定',
    (highlights.log_patterns_warming_up_total > 0 || highlights.new_log_patterns_out_of_retention) && '初出ログの判定範囲に制限あり',
    includesEvents && (highlights.config_changes == null
      ? '構成変更は未判定'
      : `構成変更 ${highlights.config_changes_total} 件`),
    ...(showBaseline ? baselineSummaryParts(highlights) : []),
    omittedKinds.length > 0 && `一覧の${omittedKinds.join('・')}を省略`,
  ].filter(Boolean).join('・')

  const detectionContent = (
    <>
      {!includesEvents && <p className="hint">{eventsUnselectedText}</p>}
      <ClueChronology
        source={highlights}
        timeZone={timeZone}
        hasUnjudgedClues={!hasCollectedSources || highlights.first_signal === undefined || logsNotCollected !== null
          || omittedKinds.length > 0 || typeof patternCount !== 'number' || omitted.length > 0 || typeof changesCount !== 'number'}
      />
      {onOpenTargetChanges && (
        <button type="button" className="btn btn--gray" onClick={onOpenTargetChanges}>対象の構成変更を見る</button>
      )}
      <div className="timeline-highlights__grid">
        {first ? (
          <FirstSignalCard first={first} clueActions={clueActions} timeZone={timeZone} />
        ) : hasCollectedSources && highlights.first_signal === null && (
          <p className="hint">取得できた範囲を判定しましたが、最初の兆候はありません。</p>
        )}
        {patternRows.length > 0 ? (
          <section className="timeline-highlights__card timeline-highlights__grouped" aria-labelledby={headingId}>
            <h4 id={headingId}>検知した障害パターン</h4>
            <ul>
              {patternRows.map((row) => {
                if (row.kind === 'group') {
                  const key = groupKeys.get(row.group)!
                  return (
                    <DetectedPatternGroupItem
                      key={key}
                      group={row.group}
                      memberHistory={memberHistory}
                      open={openGroups.has(key)}
                      onToggle={(open) => toggleGroup(key, open)}
                      clueActions={clueActions}
                      timeZone={timeZone}
                      onSetAnchor={onSetAnchor}
                      showingSaved={showingSaved}
                    />
                  )
                }
                const pattern = row.detection
                return (
                  <DetectedPatternItem
                    key={JSON.stringify([
                      pattern.pattern_id, pattern.vcenter_id, pattern.entity_moid, pattern.first_utc,
                      pattern.event_ids[0] ?? pattern.last_utc,
                    ])}
                    pattern={pattern}
                    clueActions={clueActions}
                    timeZone={timeZone}
                    onSetAnchor={onSetAnchor}
                    showingSaved={showingSaved}
                  />
                )
              })}
            </ul>
            {remaining > 0 ? <p className="hint">ほかに {remaining} 件</p> : null}
          </section>
        ) : null}
        {patternsEvaluated && patternTotal === 0 && (
          <p className="hint">判定しましたが、この期間に障害パターンは検知されませんでした。</p>
        )}
        {noSavedPatterns && <p className="hint">障害パターンの検知記録なし</p>}
        {showConfigChanges && (
          <ConfigChangesCard
            highlights={highlights}
            anchorUtc={anchorUtc}
            clueActions={clueActions}
            timeZone={timeZone}
            onFilterEntity={onFilterEntity}
            onSetAnchor={onSetAnchor}
          />
        )}
        {top.length > 0 ? (
          <div className="timeline-highlights__card">
            <h4>影響の大きい対象</h4>
            <ul>
              {top.map((e) => {
                const link = clueActions.find(e)
                return (
                  <li key={JSON.stringify([e.vcenter_id, e.entity_name, e.entity_moid])} {...clueFocusProps(link)}>
                    <button
                      type="button"
                      className="btn btn--gray timeline-highlights__link"
                      onClick={() => onFilterEntity(e.entity_name, e.vcenter_id, e.vcenter_id ? e.entity_moid : undefined)}
                    >
                      {e.entity_name}
                    </button>{' '}
                    <span className="timeline-highlights__meta">
                      {e.vcenter_name ? `${e.vcenter_name}・` : ''}
                      {e.item_count} 件・最初 {formatIsoInTimeZone(e.first_seen_utc, timeZone)}
                    </span>
                    <div className="timeline-highlights__actions">
                      <ClueRowActions link={link} highlight={clueActions.highlight} />
                    </div>
                  </li>
                )
              })}
            </ul>
          </div>
        ) : null}
      </div>
      {omitted.length > 0 ? (
        <p className="hint timeline-highlights__omitted" role="note">
          件数が多すぎるため判定しなかったパターンがあります（{omitted.map((id) => patternTitles.get(id) ?? id).join('、')}）。
        </p>
      ) : null}
    </>
  )
  const comparisonContent = (
    <>
      {!includesLogs && !showLogPatterns && !highlights.unusual_log_hosts && (
        <p className="hint">ログは取得していません（調査条件の種別で選んでいません）。</p>
      )}
      {!includesMetrics && highlights.unusual_metrics == null && (
        <p className="hint">指標は取得していません（調査条件の種別で選んでいません）。</p>
      )}
      <div className="timeline-highlights__grid">
        {includesEvents || fresh.length > 0
          ? <NewEventTypesCard types={fresh} timeZone={timeZone} clueActions={clueActions} />
          : <p className="hint">{eventsUnselectedText}</p>}
        {showLogPatterns && (
          <NewLogPatternsCard highlights={highlights} period={period} timeZone={timeZone} onSetAnchor={onSetAnchor} />
        )}
        {showBaseline && (
          <BaselineCards highlights={highlights} period={period} timeZone={timeZone} entityFiltered={entityFiltered} clueActions={clueActions} />
        )}
        {!showBaseline && (includesEvents || includesMetrics || includesLogs) && (
          <p className="hint">平常との比較は判定していません。</p>
        )}
      </div>
      {highlights.baseline_status === 'ok' && (
        <p className="hint">平常との比較は、直近 {highlights.baseline_weeks ?? '-'} 週の同じ曜日・同じ時間帯と比べています。</p>
      )}
    </>
  )

  return (
    <>
      <div className="timeline-highlights__summary">
        {!selectedAlarmClues && (first || top[0]) && (
          <p className="timeline-highlights__summary-clues">
            {first && <span>最初の兆候 {formatIsoInTimeZone(first.timestamp_utc, timeZone)}</span>}
            {top[0] && <span>影響の大きい対象 {top[0].entity_name}（{top[0].item_count} 件）</span>}
          </p>
        )}
        {(selectedAlarmClues?.summary || summary) && (
          <p className="hint">{selectedAlarmClues?.summary ?? summary}</p>
        )}
      </div>
      <p className="hint">
        最初の兆候・影響の大きい対象・障害パターン・構成変更などを自動で抽出します。
        {alarmPicker && 'アラームを選ぶと、その発生前後に絞った手掛かりを出します。'}
      </p>
      {alarmPicker}
      {!selectedAlarmClues && omittedKinds.length > 0 && (
        <p className="hint">一覧の{omittedKinds.join('・')}は件数の上限を超えたため取得していません。</p>
      )}
      <div className="timeline-highlights__tabs" role="tablist" aria-label="手掛かりの分類">
        {CLUE_TABS.map((id, index) => {
          const { title, detail } = tabLabels[index]
          return (
            <button
              key={id}
              type="button"
              role="tab"
              id={`${tabId}-${id}-tab`}
              aria-controls={`${tabId}-${id}-panel`}
              aria-label={detail ? `${title}（${detail}）` : title}
              aria-selected={tab === id}
              tabIndex={tab === id ? 0 : -1}
              ref={(button) => { tabButtons.current[index] = button }}
              onClick={() => onChangeTab(id)}
              onKeyDown={(event) => moveTab(event, index)}
            >
              <span>{title}</span>
              {detail && <span className="timeline-highlights__tab-count">{detail}</span>}
            </button>
          )
        })}
      </div>
      {CLUE_TABS.map((id) => (
        <div
          key={id}
          role="tabpanel"
          className="timeline-highlights__tabpanel"
          id={`${tabId}-${id}-panel`}
          aria-labelledby={`${tabId}-${id}-tab`}
          hidden={tab !== id}
          tabIndex={tab === id ? 0 : -1}
        >
          {tab === id && (selectedAlarmClues ? selectedAlarmClues.content : (
            <section aria-label="期間全体の手掛かり">
              {logsNotCollected && <p className="hint">{logScopeNote(logsNotCollected, 'clues')}</p>}
              {showEmptyNotice && emptyNotice}
              {id === 'detection' ? detectionContent : comparisonContent}
            </section>
          ))}
        </div>
      ))}
    </>
  )
}
