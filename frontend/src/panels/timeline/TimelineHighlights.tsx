import { useId, type ReactNode, type Ref } from 'react'
import type { TimelineConfigChange, TimelineDetectedPattern, TimelineHighlights as Highlights, TimelineViewItem } from '../../api/schemas'
import type { AlarmClueConditions } from '../../api/schemas/incidentTimelineAlarmClues'
import type { TimelineNewLogPattern } from '../../api/schemas/logPatterns'
import { useAuth } from '../../auth/useAuth'
import { BaselineCards, baselineSummaryParts } from './TimelineBaselineCards'
import { TimelineConfigDiffList } from './TimelineConfigDiffList'
import { TimelineCardIncidentButton } from './TimelineIncidentButtons'
import { SeverityBadge } from '../../components/badges'
import { correlationHash } from '../../routing/correlationRange'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, type TimelineConditions } from '../../routing/timelineHash'
import { logSeverityForRank } from '../logs/logSeverity'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { CONFIG_CHANGE_LABELS, KIND_LABELS, LEVEL_BADGE_CLASS, LEVEL_LABELS, titleStartsWithEntity } from './timelineLabels'

type Props = {
  highlights: Highlights
  detailsRef?: Ref<HTMLDetailsElement>
  alarmPicker?: ReactNode
  selectedAlarmClues?: { summary: string; content: ReactNode }
  patternTitles: ReadonlyMap<string, string>
  /** リストに載っている行の id。打ち切りで載っていない行は、クリックで移動できない。 */
  listedIds: ReadonlySet<string>
  includesEvents: boolean
  onOpenTargetChanges?: () => void
  includesLogs: boolean
  showingSaved: boolean
  /** 読み込んだ条件が対象（entity）で絞られていたか。 */
  entityFiltered: boolean
  omittedKinds: readonly string[]
  anchorUtc: string | null
  period: { from: string; to: string }
  timeZone: string
  onRevealItem: (id: string) => void
  onFilterEntity: (entityName: string, vcenterId: string | null | undefined, entityMoid?: string | null) => void
  onSetAnchor: (timestampUtc: string) => void
}

function firstSignalLabel(item: TimelineViewItem): string {
  // ログの行はタイトルが「ホスト名 ログの種類」で、対象名が重なる。重ねて出さない
  if (titleStartsWithEntity(item.title, item.entity_name)) return item.title
  return [item.entity_name, item.title].filter(Boolean).join(' / ')
}

export function FirstSignalCard({ first, listedIds, timeZone, onRevealItem, onSetAnchor, canSetAnchor = true }: {
  first: TimelineViewItem
  onSetAnchor?: Props['onSetAnchor']
  canSetAnchor?: boolean
} & Pick<Props, 'listedIds' | 'timeZone' | 'onRevealItem'>) {
  const label = firstSignalLabel(first)
  const inList = listedIds.has(first.id)
  return (
    <div className="timeline-highlights__card">
      <h4>最初の兆候</h4>
      <p>
        {formatIsoInTimeZone(first.timestamp_utc, timeZone)}{' '}
        <span className={LEVEL_BADGE_CLASS[first.level]}>{LEVEL_LABELS[first.level]}</span>{' '}
        <span className="timeline-highlights__kind">{KIND_LABELS[first.kind]}</span>
      </p>
      {(!inList || onSetAnchor) && <p>{label}</p>}
      {inList ? (
        <button type="button" className="btn btn--gray timeline-highlights__link" onClick={() => onRevealItem(first.id)}>
          {onSetAnchor ? '一覧で見る' : label}
        </button>
      ) : onSetAnchor ? (
        canSetAnchor && (
          <button type="button" className="btn btn--gray timeline-highlights__link" onClick={() => onSetAnchor(first.timestamp_utc)}>
            ここを起点にする
          </button>
        )
      ) : (
        <p className="hint">この出来事は表示件数の上限により一覧に含まれていません。</p>
      )}
    </div>
  )
}

export function NewEventTypesCard({ types, timeZone }: { types: Highlights['new_event_types']; timeZone: string }) {
  return (
    <div className="timeline-highlights__card">
      <h4>初めて出たイベント種別</h4>
      <ul>
        {types.map((type) => (
          <li key={type.event_type}>
            <span className="timeline-highlights__type">{type.event_type}</span>{' '}
            <span className="timeline-highlights__meta">
              {type.count} 件・最大スコア {type.max_score}・最初 {formatIsoInTimeZone(type.first_seen_utc, timeZone)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function DetectedPatternItem({ pattern, timeZone, onSetAnchor }: {
  pattern: TimelineDetectedPattern
  timeZone: string
  onSetAnchor: Props['onSetAnchor']
}) {
  const id = useId()
  const titleId = `${id}-title`
  const entityId = `${id}-entity`
  const deviceId = `${id}-device`
  const timeId = `${id}-time`
  const sameTime = parseApiUtcInstantMs(pattern.first_utc) === parseApiUtcInstantMs(pattern.last_utc)
  const firstTime = formatIsoInTimeZone(pattern.first_utc, timeZone)
  const time = sameTime ? firstTime : `${firstTime} ～ ${formatIsoInTimeZone(pattern.last_utc, timeZone)}`
  const canLink = useAuth().hasRole('operator')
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

  return (
    <li>
      <p>
        <strong id={titleId}>{pattern.title}</strong>{' '}
        <span className={LEVEL_BADGE_CLASS[pattern.level]}>{LEVEL_LABELS[pattern.level]}</span>
      </p>
      <p className="timeline-highlights__meta">
        <span id={entityId}>{entity}</span>
        {pattern.vcenter_name ? <>・<span>{pattern.vcenter_name}</span></> : null}
        ・<span>{eventCount}</span>
      </p>
      {deviceLabel && <p className="timeline-highlights__meta" id={deviceId}>{deviceLabel}</p>}
      <p className="timeline-highlights__meta" id={timeId}>{time}</p>
      <details>
        <summary aria-describedby={descriptionIds}>説明</summary>
        <p className="timeline-highlights__meta">{pattern.description}</p>
      </details>
      <button
        type="button"
        className="btn btn--gray timeline-highlights__link"
        aria-describedby={descriptionIds}
        onClick={() => onSetAnchor(pattern.first_utc)}
      >
        ここを起点にする
      </button>
      {canLink && (
        <TimelineCardIncidentButton
          card={pattern}
          describedBy={deviceLabel ? descriptionIds : undefined}
          selectionSummary={selectionSummary}
        />
      )}
    </li>
  )
}

function ConfigChangeItem({ change, listedIds, timeZone, onRevealItem, onFilterEntity, onSetAnchor, canSetAnchor = true }: {
  change: TimelineConfigChange
  canSetAnchor?: boolean
  onFilterEntity?: Props['onFilterEntity']
} & Pick<Props, 'listedIds' | 'timeZone' | 'onRevealItem' | 'onSetAnchor'>) {
  const canLink = useAuth().hasRole('operator')
  const target = change.entity_name || change.entity_moid
  const vcenter = change.vcenter_name || change.vcenter_id
  const sameTime = parseApiUtcInstantMs(change.first_utc) === parseApiUtcInstantMs(change.last_utc)
  const lastTime = formatIsoInTimeZone(change.last_utc, timeZone)
  const time = sameTime ? lastTime : `${formatIsoInTimeZone(change.first_utc, timeZone)} ～ ${lastTime}`
  const users = change.user_names.join('、')
  const context = [change.label, target, vcenter, users, time].filter(Boolean).join('・')
  const eventId = change.event_ids.find((id) => listedIds.has(`event:${id}`))
  const filterMoid = change.vcenter_id ? change.entity_moid : null

  return (
    <li>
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
        {canLink && <TimelineCardIncidentButton card={change} />}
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
        {eventId !== undefined ? (
          <button
            type="button"
            className="btn btn--gray timeline-highlights__link"
            aria-label={`一覧の行へ移動（${context}）`}
            onClick={() => onRevealItem(`event:${eventId}`)}
          >
            一覧の行へ移動
          </button>
        ) : null}
      </div>
    </li>
  )
}

export function ConfigChangesCard({ highlights, anchorUtc, showingSaved = false, scope, canSetAnchor, ...actions }: Pick<Props,
  'anchorUtc' | 'listedIds' | 'timeZone' | 'onRevealItem' | 'onSetAnchor'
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
        <p>{scope ? '発生までに構成変更はありません' : anchorUtc ? '起点までに構成変更はありません' : 'この期間に構成変更はありません'}</p>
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
        <SeverityBadge severity={logSeverityForRank(pattern.max_severity_rank)} />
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
          : 'この期間に該当する型はありません'}</p>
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

export function TimelineHighlights({
  highlights, patternTitles, listedIds, includesEvents, onOpenTargetChanges, includesLogs, showingSaved, entityFiltered, omittedKinds,
  anchorUtc, period, timeZone, onRevealItem, onFilterEntity, onSetAnchor, detailsRef, alarmPicker, selectedAlarmClues,
}: Props) {
  const headingId = useId()
  const first = highlights.first_signal ?? null
  const top = highlights.top_entities
  const fresh = highlights.new_event_types
  const patterns = highlights.detected_patterns
  const remaining = highlights.detected_patterns_total - patterns.length
  const omitted = highlights.omitted_patterns
  const showLogPatterns = includesLogs || highlights.log_patterns_backfill_pending || highlights.new_log_patterns !== null
  const showConfigChanges = includesEvents && !onOpenTargetChanges
  const showBaseline = highlights.baseline_status != null || showingSaved
  const showGrouped = patterns.length > 0 || showConfigChanges || showLogPatterns || showBaseline
  if (!alarmPicker && !showGrouped && !onOpenTargetChanges && !first && top.length === 0 && fresh.length === 0 && omitted.length === 0) return null
  const patternTotal = highlights.detected_patterns_total
  const logPatternsEvaluated = !highlights.log_patterns_backfill_pending && highlights.new_log_patterns !== null
  const summary = [
    (patternTotal > 0 || (includesEvents && omitted.length === 0 && !showingSaved)) && `障害パターン ${patternTotal} 件`,
    showingSaved && includesEvents && patternTotal === 0 && omitted.length === 0 && '障害パターンの検知記録なし',
    omitted.length > 0 && `障害パターン ${omitted.length} 種類の判定を省略`,
    (includesEvents || fresh.length > 0) && `初出イベント ${fresh.length} 種類`,
    logPatternsEvaluated && `初出ログ ${highlights.new_log_patterns_total} 種類`,
    showLogPatterns && !logPatternsEvaluated && '初出ログは未判定',
    (highlights.log_patterns_warming_up_total > 0 || highlights.new_log_patterns_out_of_retention) && '初出ログの判定範囲に制限あり',
    includesEvents && (highlights.config_changes == null
      ? '構成変更は未判定'
      : `構成変更 ${highlights.config_changes_total} 件`),
    ...(showBaseline ? baselineSummaryParts(highlights) : []),
    omittedKinds.length > 0 && `一覧の${omittedKinds.join('・')}を省略`,
  ].filter(Boolean).join('・')

  const periodContent = (
    <section aria-label="期間全体の手掛かり">
      {onOpenTargetChanges && (
        <button type="button" className="btn btn--gray" onClick={onOpenTargetChanges}>対象の構成変更を見る</button>
      )}
      <div className="timeline-highlights__grid">
        {first && (
          <FirstSignalCard first={first} listedIds={listedIds} timeZone={timeZone} onRevealItem={onRevealItem} />
        )}
        {top.length > 0 ? (
          <div className="timeline-highlights__card">
            <h4>影響の大きい対象</h4>
            <ul>
              {top.map((e) => (
                <li key={JSON.stringify([e.vcenter_id, e.entity_name, e.entity_moid])}>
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
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {fresh.length > 0 && <NewEventTypesCard types={fresh} timeZone={timeZone} />}
      </div>
      {showGrouped && (
        <div className="timeline-highlights__grid">
          {patterns.length > 0 ? (
            <section className="timeline-highlights__card timeline-highlights__grouped" aria-labelledby={headingId}>
              <h4 id={headingId}>検知した障害パターン</h4>
              <ul>
                {patterns.map((pattern) => (
                  <DetectedPatternItem
                    key={JSON.stringify([
                      pattern.pattern_id, pattern.vcenter_id, pattern.entity_moid, pattern.first_utc,
                      pattern.event_ids[0] ?? pattern.last_utc,
                    ])}
                    pattern={pattern}
                    timeZone={timeZone}
                    onSetAnchor={onSetAnchor}
                  />
                ))}
              </ul>
              {remaining > 0 ? <p className="hint">ほかに {remaining} 件</p> : null}
            </section>
          ) : null}
          {showConfigChanges ? (
            <ConfigChangesCard
              highlights={highlights}
              anchorUtc={anchorUtc}
              listedIds={listedIds}
              timeZone={timeZone}
              onRevealItem={onRevealItem}
              onFilterEntity={onFilterEntity}
              onSetAnchor={onSetAnchor}
            />
          ) : null}
          {showLogPatterns && (
            <NewLogPatternsCard highlights={highlights} period={period} timeZone={timeZone} onSetAnchor={onSetAnchor} />
          )}
          {showBaseline && (
            <BaselineCards highlights={highlights} period={period} timeZone={timeZone} entityFiltered={entityFiltered} />
          )}
        </div>
      )}
      {highlights.baseline_status === 'ok' && (
        <p className="hint">平常との比較は、直近 {highlights.baseline_weeks ?? '-'} 週の同じ曜日・同じ時間帯と比べています。</p>
      )}
      {omitted.length > 0 ? (
        <p className="hint timeline-highlights__omitted" role="note">
          件数が多すぎるため判定しなかったパターンがあります（{omitted.map((id) => patternTitles.get(id) ?? id).join('、')}）。
        </p>
      ) : null}
    </section>
  )

  return (
    <details ref={detailsRef} className="timeline-disclosure timeline-highlights">
      <summary>
        <strong>自動で見つけた手掛かり</strong>{' '}
        {!selectedAlarmClues && (first || top[0]) && (
          <span className="timeline-disclosure__clues">
            {first && <span>最初の兆候 {formatIsoInTimeZone(first.timestamp_utc, timeZone)}</span>}
            {top[0] && <span>影響の大きい対象 {top[0].entity_name}（{top[0].item_count} 件）</span>}
          </span>
        )}
        {(selectedAlarmClues?.summary || summary) && (
          <span className="timeline-disclosure__note">{selectedAlarmClues?.summary ?? summary}</span>
        )}
      </summary>
      <p className="hint">
        最初の兆候・影響の大きい対象・障害パターン・構成変更などを自動で抽出します。
        {alarmPicker && 'アラームを選ぶと、その発生前後に絞った手掛かりを出します。'}
      </p>
      {alarmPicker}
      {selectedAlarmClues ? selectedAlarmClues.content : periodContent}
    </details>
  )
}
