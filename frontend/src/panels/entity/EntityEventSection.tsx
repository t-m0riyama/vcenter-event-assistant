import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'

import { getEntityEvents } from '../../api/entities'
import type { EventRow } from '../../api/schemas'
import { ScoreBadge, SeverityBadge } from '../../components/badges'
import { ListState } from '../../components/ListState'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import { correlationHash } from '../../routing/correlationRange'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'
import { RelatedEntityMark } from '../timeline/RelatedEntityMark'
import { TimelineConfigDiffSection } from '../timeline/TimelineConfigDiffSection'
import type { EntitySectionProps } from './entitySections'

/** 詳細画面のイベントのスコアの下限（計画書 9 章の 7）。タイムラインの既定と同じ。リンクにも渡す。 */
export const ENTITY_EVENTS_MIN_SCORE = 1
/** 一覧に出す新しいイベントの数と、種類の内訳に出す種類の数。 */
const NEWEST_ROWS = 10
const TOP_TYPES = 5

/** 構成の差分を記録していない種類（計画書 6.3）。要求も送らない。 */
export const NO_CONFIG_DIFFS_NOTE = 'この種類（データストア・ネットワーク）の構成の差分は記録していません。'
/** クラスタの一覧に出るもの（計画書 6.2。子の表の所属の役割は除く）。 */
export const CLUSTER_EVENTS_NOTE = 'クラスタが主な対象のイベント（HA・DRS・構成の変更など）と、所属以外の役割でクラスタが含まれるイベントを出します。クラスタに属する VM・ホストのイベントは、それぞれの詳細画面で見られます。'

type EventsResult = { items: EventRow[]; total: number }

/** 種類ごとの件数（多い順、同じ件数は種類の名前の順）。 */
function topTypes(items: readonly EventRow[]): { type: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const item of items) counts.set(item.event_type, (counts.get(item.event_type) ?? 0) + 1)
  return [...counts].map(([type, count]) => ({ type, count }))
    .sort((a, b) => b.count - a.count || a.type.localeCompare(b.type))
    .slice(0, TOP_TYPES)
}

/**
 * 「タイムラインですべて見る」の URL。名前は渡さず、vCenter・moid・期間・スコアの下限だけを渡す（計画書 6.2、9 章の 20）。
 * 期間は区画と同じ固定の窓（from・to）にする。直近 N 時間で開くと、押した時刻までの窓になり、区画と行がずれる。
 * スコアの下限はタイムラインの既定と同じでも書く（既定が変わっても、詳細画面と同じ件数を開くため）。
 */
function timelineHref(vcenterId: string, moid: string, period: EntitySectionProps['period']): string {
  const hash = buildTimelineHash({
    ...DEFAULT_TIMELINE_CONDITIONS,
    range: { mode: 'fixed', from: period.from, to: period.to },
    vcenterId,
    entityMoid: moid,
    minScore: ENTITY_EVENTS_MIN_SCORE,
  })
  const [path, query = ''] = hash.split('?', 2)
  const params = new URLSearchParams(query)
  params.set('min_score', String(ENTITY_EVENTS_MIN_SCORE))
  return `${path}?${params}`
}

function EntityEvents({ vcenterId, moid, active, period, refreshRevision }: Pick<EntitySectionProps, 'vcenterId' | 'moid' | 'active' | 'period' | 'refreshRevision'>) {
  const { timeZone } = useTimeZone()
  const titleId = useId()
  const typesId = useId()
  // 条件の鍵は対象だけにする。期間はパネルが進めるので、進んだら表示を残したまま取り直す（下の effect）。
  // 取得は呼んだときの描画の期間を読む（useListLoad は load の時点の条件を使う）
  const key = JSON.stringify([vcenterId, moid])
  const [state, setState] = useState<{ key: string; data: EventsResult } | null>(null)
  const list = useListLoad<EventsResult>(
    active
      ? {
          key,
          fetch: (signal) => getEntityEvents(
            { vcenter_id: vcenterId, entity_moid: moid, from: period.from, to: period.to, min_score: ENTITY_EVENTS_MIN_SCORE },
            signal,
          ),
        }
      : null,
    { onData: (data) => setState({ key, data }), onClear: () => setState(null) },
  )
  const listRef = useRef(list)
  useLayoutEffect(() => {
    listRef.current = list
  })
  // パネルが期間を進めたら、前の行を残したまま取り直す（自動更新はしないが、パネルの期間に合わせる）。
  // 前の期間の取得が進行中でも合流せず、新しい期間で取り直す（force）
  const seenRevision = useRef(refreshRevision)
  useEffect(() => {
    if (seenRevision.current === refreshRevision) return
    seenRevision.current = refreshRevision
    if (active) void listRef.current.load({ background: true, force: true })
  }, [refreshRevision, active])

  const data = state?.key === key ? state.data : null
  const types = data ? topTypes(data.items) : []
  const partial = data !== null && data.total > data.items.length
  return (
    <section className="entity-events__list" aria-labelledby={titleId}>
      <h4 id={titleId} className="entity-alarms__subtitle">直近のイベント</h4>
      <ListState
        list={list}
        noun="イベント"
        hasRows={data !== null && data.items.length > 0}
        timeZone={timeZone}
        retryLabel="イベントを再試行"
        empty="この期間に、スコア 1 以上のイベントはありません。"
      >
        {data && (
          <>
            <p className="entity-events__count">スコア 1 以上のイベント: {data.total} 件</p>
            <p id={typesId} className="hint">
              多い種類{partial ? `（全 ${data.total} 件のうち、新しい ${data.items.length} 件の内訳）` : ''}
            </p>
            <ul className="entity-events__types" aria-label="多い種類" aria-describedby={typesId}>
              {types.map(({ type, count }) => <li key={type}>{type} {count} 件</li>)}
            </ul>
            <div className="table-scroll">
              <table className="table">
                <caption className="visually-hidden">新しい順の {Math.min(NEWEST_ROWS, data.items.length)} 件</caption>
                <thead>
                  <tr><th>時刻</th><th>種別</th><th>対象</th><th>重大度</th><th>スコア</th><th>操作</th></tr>
                </thead>
                <tbody>
                  {data.items.slice(0, NEWEST_ROWS).map((event) => (
                    <tr key={event.id}>
                      <td>{formatIsoInTimeZone(event.occurred_at, timeZone)}</td>
                      <td className="entity-events__type">{event.event_type}</td>
                      <td>
                        {event.entity_name || event.entity_moid || '—'}{' '}
                        <RelatedEntityMark item={{ entity_match: event.entity_match ?? null }} />
                      </td>
                      <td><SeverityBadge severity={event.severity} /></td>
                      <td><ScoreBadge score={event.notable_score} /></td>
                      <td>
                        <TimelineLink
                          at={event.occurred_at}
                          vcenterId={vcenterId}
                          entityMoid={moid}
                          ariaLabel={`${event.event_type}（${formatIsoInTimeZone(event.occurred_at, timeZone)}）の前後をタイムラインで開く`}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </ListState>
      <p className="entity-events__more">
        <a className="timeline-link" href={timelineHref(vcenterId, moid, period)}>タイムラインですべて見る</a>
        <a
          className="timeline-link"
          href={correlationHash('events', {
            vcenterId, from: period.from, to: period.to, minScore: String(ENTITY_EVENTS_MIN_SCORE), entityMoid: moid,
          })}
        >
          イベント一覧ですべて見る
        </a>
      </p>
    </section>
  )
}

/**
 * 対象の詳細画面の「直近のイベントと構成の差分」の区画（計画書 6.2・6.3、Issue #553 の PR D）。
 *
 * - イベントは moid で絞る（主な対象と関連する対象。名前では補わない）。期間は ``[from, to)``、スコアは 1 以上で、
 *   同じ条件のタイムラインと同じイベントになる。
 * - 構成の差分は、記録のある種類（VM・ホスト・クラスタ。種類が分からないときも読む）だけ読む。
 * - 自分では自動更新しない（計画書 9 章の 17）。期間はパネルが決めて渡す（``useEntityPeriod``）。パネルが期間を
 *   進めたら（自動更新の間隔、表示に戻ったとき）、前の結果を残したまま新しい期間で読み直す。
 */
export function EntityEventSection({ vcenterId, moid, kind, period, refreshRevision, active }: EntitySectionProps) {
  const { timeZone } = useTimeZone()
  const noDiffsId = useId()
  const recordsDiffs = kind !== 'datastore' && kind !== 'network'
  return (
    <div className="entity-events">
      {kind === 'cluster' && <p className="hint">{CLUSTER_EVENTS_NOTE}</p>}
      <EntityEvents vcenterId={vcenterId} moid={moid} active={active} period={period} refreshRevision={refreshRevision} />
      {recordsDiffs ? (
        active && (
          <TimelineConfigDiffSection
            query={{ vcenter_id: vcenterId, entity_moid: moid, from: period.from, to: period.to }}
            timeZone={timeZone}
            showingSaved={false}
            // 期間が進むたびに「更新中…」を読み上げない（区画は作り直さずに期間だけ進む。前の結果は残る）
            quiet
            headingLevel={4}
          />
        )
      ) : (
        <section className="timeline-config-diffs" aria-labelledby={noDiffsId}>
          <h4 id={noDiffsId} className="timeline-section-title">構成の差分</h4>
          <p className="hint">{NO_CONFIG_DIFFS_NOTE}</p>
        </section>
      )}
    </div>
  )
}
