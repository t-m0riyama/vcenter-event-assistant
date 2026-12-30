import { Fragment, useEffect, useRef } from 'react'

import type { MetricsFocus } from '../../hooks/metricsReplay'
import type { TimelineViewItem } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { TimelineRowIncidentButton } from './TimelineIncidentButtons'
import { ScoreBadge } from '../../components/badges'
import { ExplainInChatButton } from '../../components/ExplainInChatButton'
import type { GuideLoader } from './eventTypeGuideLoader'
import { TimelineEventGuide } from './TimelineEventGuide'
import { alertStateLabel } from '../../alerts/alertStateLabel'
import { excerpt, formatPct, itemLogKind, itemTitleBesideEntity, KIND_LABELS, LEVEL_BADGE_CLASS, LEVEL_LABELS } from './timelineLabels'
import { correlationHashForItem, metricIntervalText, metricsFocusForItem } from './timelineModel'
import { scrollTimelineTarget } from './timelineScroll'
import { rowClueLabel, type ClueLink } from './clueLinks'
import { RelatedEntityMark } from './RelatedEntityMark'

type Props = {
  items: readonly TimelineViewItem[]
  timeZone: string
  nearestAnchorId: string | null
  emphasizeNearest?: boolean
  expandedIds: ReadonlySet<string>
  highlightedIds: ReadonlySet<string> | undefined
  cluesByRow: ReadonlyMap<string, readonly ClueLink[]>
  onGoToClue: (key: string) => void
  onToggle: (id: string) => void
  /**
   * 最初の兆候などからの移動の要求。`nonce` が変わるたびにスクロールしてフォーカスする。
   * `block` が無いときは、強調中は上端、それ以外は中央に出す。
   */
  reveal: { id: string; nonce: number; expand: boolean; block?: 'center' } | null
  /** `reveal` の行へスクロールしてフォーカスを移したあとに呼ぶ。 */
  onRevealed?: () => void
  guideLoader: GuideLoader
  onFilterEntity: (entityName: string, vcenterId: string | null | undefined, entityMoid?: string | null) => void
  onSetAnchor: (timestampUtc: string) => void
  /** 渡すと、vCenter のある行に「グラフで開く」を出す。 */
  onOpenInMetrics?: (focus: MetricsFocus) => void
  /** 保存結果（スナップショット）の表示中か。「この出来事を説明させる」でチャットに伝える。 */
  showingSaved?: boolean
}

function rowDomId(id: string): string {
  return `timeline-item-${id.replace(/[^A-Za-z0-9_-]/g, '_')}`
}

/** サーバが切るメッセージの上限（文字数）。 */
const LOG_MESSAGE_LIMIT = 1000

/** `ref` の構造化した値があるか（古いサーバ・追加前のバックエンドの応答には無い）。 */
function hasStructuredMetric(item: TimelineViewItem): boolean {
  return item.kind === 'metric' && item.ref.peak_value != null
}

/** 「ピーク 92.5%（時刻）」。時刻は設定のタイムゾーンで書く。 */
function peakText(item: TimelineViewItem, timeZone: string): string {
  const { peak_value, peak_at_utc } = item.ref
  if (peak_value == null) return ''
  const at = peak_at_utc ? `（${formatIsoInTimeZone(peak_at_utc, timeZone)}）` : ''
  return `ピーク ${formatPct(peak_value)}${at}`
}

/**
 * 区間の長さを文章で書く（記号の「～」に頼らず、スクリーンリーダーで「いつからいつまで」と読める）。
 * 期間の端で続いている超過は、始まり・終わりを言い切らない（{@link metricIntervalText}）。
 */
function IntervalText({ item, timeZone }: { item: TimelineViewItem; timeZone: string }) {
  return (
    <span className="timeline-row__interval">
      {metricIntervalText(item, (iso) => formatIsoInTimeZone(iso, timeZone))}
    </span>
  )
}

function ItemRow({
  item,
  timeZone,
  isNearest,
  emphasizeEntry,
  expanded,
  isRevealed,
  isHighlighted,
  clues,
  onGoToClue,
  onToggle,
  guideLoader,
  onFilterEntity,
  onSetAnchor,
  onOpenInMetrics,
  showingSaved,
}: {
  item: TimelineViewItem
  timeZone: string
  isNearest: boolean
  emphasizeEntry: boolean
  expanded: boolean
  isRevealed: boolean
  isHighlighted: boolean
  clues: readonly ClueLink[] | undefined
  onGoToClue: Props['onGoToClue']
  onToggle: () => void
  guideLoader: GuideLoader
  onFilterEntity: Props['onFilterEntity']
  onSetAnchor: Props['onSetAnchor']
  onOpenInMetrics: Props['onOpenInMetrics']
  showingSaved?: boolean
}) {
  const metricsFocus = onOpenInMetrics ? metricsFocusForItem(item) : null
  const domId = rowDomId(item.id)
  const eventsHref = correlationHashForItem('events', item)
  const logsHref = correlationHashForItem('logs', item)
  const merged = item.count > 1
  const classes = [
    'timeline-row',
    `timeline-row--${item.level}`,
    isNearest ? 'timeline-row--nearest' : '',
    isRevealed ? 'timeline-row--revealed' : '',
    isHighlighted ? 'timeline-row--highlighted' : '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <li id={domId} className={classes} data-item-id={item.id} data-entry-emphasis={emphasizeEntry || undefined}>
      <button
        type="button"
        id={`${domId}-button`}
        className="timeline-row__summary"
        aria-expanded={expanded}
        aria-controls={`${domId}-detail`}
        onClick={onToggle}
      >
        <span className="timeline-row__time">
          {formatIsoInTimeZone(item.timestamp_utc, timeZone)}
        </span>
        <span className="timeline-row__chips">
          <span className="timeline-row__kind">{KIND_LABELS[item.kind]}</span>
          <span className={LEVEL_BADGE_CLASS[item.level]}>{LEVEL_LABELS[item.level]}</span>
          {item.config_change_kind ? (
            <span className="timeline-row__kind timeline-row__config-change">構成変更</span>
          ) : null}
          <RelatedEntityMark item={item} />
          {merged ? (
            <span className="timeline-row__count">
              ×{item.count}
              {item.end_utc ? `（最後 ${formatIsoInTimeZone(item.end_utc, timeZone)}）` : ''}
            </span>
          ) : null}
          {isNearest ? <span className="timeline-row__anchor-mark">◆ 起点に最も近い</span> : null}
          {isHighlighted ? <span className="timeline-row__kind timeline-row__highlight-mark">選択中</span> : null}
        </span>
        {item.entity_name ? <span className="timeline-row__entity">{item.entity_name}</span> : null}
        <span className="timeline-row__title">{itemTitleBesideEntity(item)}</span>
        {item.kind === 'metric' ? (
          <>
            <IntervalText item={item} timeZone={timeZone} />
            {hasStructuredMetric(item) ? (
              <span className="timeline-row__peak">
                {[
                  peakText(item, timeZone),
                  item.ref.threshold_pct != null ? `しきい値 ${formatPct(item.ref.threshold_pct)}` : '',
                  item.ref.sample_count != null ? `サンプル ${item.ref.sample_count} 件` : '',
                ]
                  .filter(Boolean)
                  .join('・')}
              </span>
            ) : item.detail ? (
              <span className="timeline-row__excerpt">{excerpt(item.detail)}</span>
            ) : null}
          </>
        ) : item.detail ? (
          <span className="timeline-row__excerpt">{excerpt(item.detail)}</span>
        ) : null}
      </button>
      {clues?.length ? (
        <div className="timeline-row__clues" role="group" aria-label="関連する手掛かり">
          <span aria-hidden="true">手掛かり: </span>
          {clues.map((clue, index) => {
            const label = rowClueLabel(clue, clues)
            return (
              <Fragment key={clue.key}>
                {index > 0 && <span aria-hidden="true">、</span>}
                <button
                  type="button"
                  className="timeline-row__clue-link"
                  aria-label={`手掛かり: ${label}`}
                  onClick={() => onGoToClue(clue.key)}
                >
                  {label}
                </button>
              </Fragment>
            )
          })}
        </div>
      ) : null}
      {expanded ? (
        <div id={`${domId}-detail`} className="timeline-row__detail" role="region" aria-label={`${item.title} の詳細`}>
          <dl className="timeline-row__facts">
            {hasStructuredMetric(item) ? null : (
              <>
                <dt>メッセージ</dt>
                {item.kind === 'log' && item.detail?.trim() ? (
                  <dd className="timeline-row__message">
                    <pre className="timeline-row__log-message">{item.detail}</pre>
                    {item.detail.length >= LOG_MESSAGE_LIMIT && item.detail.endsWith('…') ? (
                      <span className="hint">
                        メッセージは {LOG_MESSAGE_LIMIT} 文字で切っています。全文はログのタブで確認してください。
                      </span>
                    ) : null}
                  </dd>
                ) : (
                  <dd className="timeline-row__message">{item.detail?.trim() ? item.detail : '—'}</dd>
                )}
              </>
            )}
            <dt>vCenter</dt>
            <dd>{item.vcenter_name ?? '—'}</dd>
            {item.entity_name ? (
              <>
                <dt>対象</dt>
                <dd>
                  {item.entity_name}
                  {item.entity_type ? `（${item.entity_type}）` : ''}
                </dd>
              </>
            ) : null}
            {item.entity_match === 'related' ? (
              <>
                <dt>絞り込んだ対象</dt>
                <dd>関連する対象として含む（このイベントの主な対象ではありません）</dd>
              </>
            ) : null}
            {item.ref.log_link_unused ? (
              <>
                <dt>ホストの対応</dt>
                <dd>使えない状態のため、このログを対象のホストに数えていません（管理者の確かめ直しが必要です）</dd>
              </>
            ) : null}
            {item.kind === 'metric' || item.kind === 'log' ? null : (
              <>
                <dt>スコア</dt>
                <dd>{item.score != null ? <ScoreBadge score={item.score} /> : '—'}</dd>
              </>
            )}
            {item.kind === 'metric' ? (
              <>
                <dt>指標</dt>
                <dd>{item.ref.metric_key ?? '—'}</dd>
                <dt>超過区間</dt>
                <dd>
                  <IntervalText item={item} timeZone={timeZone} />
                </dd>
                {item.ref.threshold_pct != null ? (
                  <>
                    <dt>しきい値</dt>
                    <dd>{formatPct(item.ref.threshold_pct)}</dd>
                  </>
                ) : null}
                {item.ref.peak_value != null ? (
                  <>
                    <dt>ピーク</dt>
                    <dd>{peakText(item, timeZone).replace(/^ピーク /, '')}</dd>
                  </>
                ) : null}
                {item.ref.sample_count != null ? (
                  <>
                    <dt>サンプル数</dt>
                    <dd>{item.ref.sample_count} 件</dd>
                  </>
                ) : null}
              </>
            ) : null}
            {item.kind === 'alert' ? (
              <>
                <dt>ルール名</dt>
                <dd>{item.ref.alert_rule_name ?? '—'}</dd>
                <dt>状態</dt>
                <dd>{alertStateLabel(item.ref.alert_state)}</dd>
              </>
            ) : null}
            {merged ? (
              <>
                <dt>まとめた件数</dt>
                <dd>
                  {item.count} 件（{formatIsoInTimeZone(item.timestamp_utc, timeZone)}
                  {item.end_utc ? ` ～ ${formatIsoInTimeZone(item.end_utc, timeZone)}` : ''}）
                </dd>
              </>
            ) : null}
          </dl>
          {item.kind === 'event' ? <TimelineEventGuide item={item} loader={guideLoader} /> : null}
          <div className="timeline-row__actions">
            <TimelineRowIncidentButton item={item} />
            {item.entity_name && item.ref.alert_rule_type !== 'event_pattern' ? (
              <button
                type="button"
                className="btn btn--gray"
                onClick={() => onFilterEntity(item.entity_name!, item.vcenter_id, item.vcenter_id ? item.ref.entity_moid : undefined)}
              >
                この対象で絞る
              </button>
            ) : null}
            <button type="button" className="btn btn--gray" onClick={() => onSetAnchor(item.timestamp_utc)}>
              ここを起点にする
            </button>
            {eventsHref ? (
              <a className="btn btn--gray" href={eventsHref}>
                イベント
              </a>
            ) : null}
            {logsHref && item.kind !== 'metric' ? (
              <a className="btn btn--gray" href={logsHref}>
                ログで開く
              </a>
            ) : null}
            {metricsFocus ? (
              <button type="button" className="btn btn--gray" onClick={() => onOpenInMetrics?.(metricsFocus)}>
                グラフ
              </button>
            ) : null}
            {/* 種別は名前の混ざらない値だけ（explainTypeName）。見出し・メッセージは入れない */}
            <ExplainInChatButton
              className="btn btn--gray"
              subject={{
                kind: KIND_LABELS[item.kind],
                typeName: explainTypeName(item),
                // 名前の分からない行は、名前の欄に moid が入る（メトリクスの超過区間）。moid は下書きに入れない
                entityName: item.entity_name !== item.ref.entity_moid ? item.entity_name : null,
                at: item.timestamp_utc,
                endAt: item.end_utc,
                vcenterId: item.vcenter_id,
                fromSavedSnapshot: showingSaved,
              }}
              timeZone={timeZone}
            />
          </div>
        </div>
      ) : null}
    </li>
  )
}

/** 出来事の一覧（縦）。行を開くと詳細と操作が出る。 */
/**
 * 「この出来事を説明させる」の種別（Issue #557）。サーバーは行の見出し（title）に名前や自由記述を混ぜて作るので、
 * 名前の混ざらない値だけを使う（incident_timeline_view.py の組み立てに合わせる）。
 * - イベント: イベント種別（見出しも同じ）
 * - アラート: 見出しは管理者の付けたルール名を含むので使わず、イベント種別か指標のキー。無ければ省く
 * - メトリクス: 見出しは指標の名前（コードの定数）としきい値だけ
 * - ログ: 見出しは「ホストの表記 ログの種類」なので使わず、ログの種類だけを渡す
 */
function explainTypeName(item: TimelineViewItem): string | null {
  const text = (value: unknown) => (typeof value === 'string' && value ? value : null)
  switch (item.kind) {
    case 'event':
      return text(item.ref.event_type)
    case 'alert':
      return text(item.ref.event_type) ?? text(item.ref.metric_key)
    case 'metric':
      return item.title
    case 'log':
      return itemLogKind(item)
    default:
      return null
  }
}

export function TimelineItemList({
  items,
  timeZone,
  nearestAnchorId,
  emphasizeNearest,
  expandedIds,
  highlightedIds,
  cluesByRow,
  onGoToClue,
  onToggle,
  reveal,
  guideLoader,
  onFilterEntity,
  onSetAnchor,
  onOpenInMetrics,
  onRevealed,
  showingSaved = false,
}: Props) {
  const lastNonce = useRef(0)
  useEffect(() => {
    if (!reveal || reveal.nonce === lastNonce.current) return
    lastNonce.current = reveal.nonce
    const button = document.getElementById(`${rowDomId(reveal.id)}-button`)
    const block = reveal.block ?? (highlightedIds?.size ? 'start' : 'center')
    scrollTimelineTarget(button, block)
    button?.focus({ preventScroll: true })
    onRevealed?.()
  }, [reveal, highlightedIds, onRevealed])

  return (
    <ol className="timeline-list" aria-label="出来事の一覧">
      {items.map((item) => (
        <ItemRow
          key={item.id}
          item={item}
          timeZone={timeZone}
          isNearest={item.id === nearestAnchorId}
          emphasizeEntry={emphasizeNearest === true && item.id === nearestAnchorId}
          expanded={expandedIds.has(item.id)}
          isRevealed={reveal?.expand === true && reveal.id === item.id}
          isHighlighted={highlightedIds?.has(item.id) ?? false}
          clues={cluesByRow.get(item.id)}
          onGoToClue={onGoToClue}
          onToggle={() => onToggle(item.id)}
          guideLoader={guideLoader}
          onFilterEntity={onFilterEntity}
          onSetAnchor={onSetAnchor}
          onOpenInMetrics={onOpenInMetrics}
          showingSaved={showingSaved}
        />
      ))}
    </ol>
  )
}
