import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { getEntityIncidents } from '../../api/entities'
import type { EntityIncidents } from '../../api/schemas/incidents'
import { ListState } from '../../components/ListState'
import { Pagination } from '../../components/Pagination'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import { incidentHash } from '../../routing/incidentHash'
import { INCIDENT_STATUS_BADGES, INCIDENT_STATUS_LABELS } from '../incidents/incidentLabels'
import type { EntitySectionProps } from './entitySections'

/** 1 ページに出すインシデントの数（API の既定と同じ）。 */
export const ENTITY_INCIDENTS_PAGE_SIZE = 50
/** 0 件の文言と、一致しない理由の注記（計画書 6.6）。 */
export const NO_INCIDENTS_TEXT = '紐付けたイベントと通知の中に、この対象はありません。'
export const NO_INCIDENTS_RELATED_NOTE = 'イベントの写しは主な対象だけを持つので、関連する対象として出たイベントでは一致しません。'
export const NO_INCIDENTS_SNAPSHOT_NOTE = '保存したスナップショットの中の対象は、ここには出ません。'

function matchesLabel(events: number, alerts: number): string {
  return [events > 0 && `イベント ${events}`, alerts > 0 && `通知 ${alerts}`].filter(Boolean).join('・')
}

/**
 * 対象の詳細画面の「紐付いている過去のインシデント」の区画（計画書 6.6、Issue #553 の PR F）。
 *
 * - この対象（vCenter と moid の完全一致）を写したイベントか通知を持つインシデントを、解決済みを含めて読む
 *   （``GET /api/entities/incidents``）。並びはインシデントの一覧と同じ（更新の新しい順）。
 * - 総数を見出しの件数に知らせる。取り直しに失敗したら前回の値と知らせる。
 * - パネルが期間を進めたら、前の結果を残したまま読み直す（ページはそのまま）。
 */
export function EntityIncidentSection({ vcenterId, moid, refreshRevision, active, reportCount }: EntitySectionProps) {
  const { timeZone } = useTimeZone()
  const [offset, setOffset] = useState(0)
  const key = JSON.stringify([vcenterId, moid, offset])
  const [state, setState] = useState<{ key: string; target: string; data: EntityIncidents } | null>(null)
  const list = useListLoad<EntityIncidents>(
    active
      ? {
          key,
          fetch: (signal) => getEntityIncidents(
            { vcenter_id: vcenterId, entity_moid: moid, limit: ENTITY_INCIDENTS_PAGE_SIZE, offset },
            signal,
          ),
        }
      : null,
    { onData: (data) => setState({ key, target: JSON.stringify([vcenterId, moid]), data }), onClear: () => setState(null) },
  )
  const listRef = useRef(list)
  useLayoutEffect(() => {
    listRef.current = list
  })
  const seenRevision = useRef(refreshRevision)
  useEffect(() => {
    if (seenRevision.current === refreshRevision) return
    seenRevision.current = refreshRevision
    if (active) void listRef.current.load({ background: true, force: true })
  }, [refreshRevision, active])

  const data = state?.key === key ? state.data : null
  // ページを替えて読み込む間も、同じ対象の総数は見出しに出し続ける
  const targetKey = JSON.stringify([vcenterId, moid])
  const total = state !== null && state.target === targetKey ? state.data.total : null
  const stale = total !== null && list.status === 'error'
  useEffect(() => {
    reportCount?.('incidents', total, stale)
  }, [reportCount, total, stale])

  const end = data ? offset + data.items.length : offset
  const paging = data !== null && data.total > ENTITY_INCIDENTS_PAGE_SIZE
  const pagination = (position: 'top' | 'bottom') => paging && (
    <Pagination
      position={position}
      total={data.total}
      start={offset + 1}
      end={end}
      canPrev={offset > 0}
      canNext={end < data.total}
      onPrev={() => setOffset(Math.max(0, offset - ENTITY_INCIDENTS_PAGE_SIZE))}
      onNext={() => setOffset(offset + ENTITY_INCIDENTS_PAGE_SIZE)}
      loading={list.status === 'loading'}
    />
  )

  return (
    <div className="entity-incidents">
      <ListState
        list={list}
        noun="インシデント"
        hasRows={data !== null && data.items.length > 0}
        timeZone={timeZone}
        retryLabel="インシデントを再試行"
        empty={NO_INCIDENTS_TEXT}
      >
        {data && data.items.length > 0 && (
          <>
            {pagination('top')}
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr><th>件名</th><th>状態</th><th>開始</th><th>最終の更新</th><th>この対象の一致</th></tr>
                </thead>
                <tbody>
                  {data.items.map((incident) => (
                    <tr key={incident.id}>
                      <td><a href={incidentHash(incident.id)}>{incident.title}</a></td>
                      <td><span className={INCIDENT_STATUS_BADGES[incident.status]}>{INCIDENT_STATUS_LABELS[incident.status]}</span></td>
                      <td>{incident.started_at ? formatIsoInTimeZone(incident.started_at, timeZone) : '—'}</td>
                      <td>{formatIsoInTimeZone(incident.updated_at, timeZone)}</td>
                      <td>{matchesLabel(incident.entity_event_count, incident.entity_alert_count)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pagination('bottom')}
          </>
        )}
      </ListState>
      {data !== null && data.total === 0 && (
        <ul className="hint entity-incidents__notes">
          <li>{NO_INCIDENTS_RELATED_NOTE}</li>
          <li>{NO_INCIDENTS_SNAPSHOT_NOTE}</li>
        </ul>
      )}
    </div>
  )
}
