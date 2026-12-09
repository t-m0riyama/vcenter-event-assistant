import { useEffect, useState } from 'react'

import { getStorageMounts } from '../../api/inventory'
import type { StorageMountsResponse } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { mountChangeText } from './mountChangeText'

/** 一覧に出す変化の上限。超えた分は件数で出す（API は新しい順に 200 件まで返す）。 */
const MOUNT_CHANGE_LIMIT = 50

function notice(mounts: StorageMountsResponse, from: string, timeZone: string) {
  if (mounts.status === 'disabled') return 'マウントの記録は無効です。'
  if (mounts.status === 'not_recorded' || !mounts.first_success_at) return 'マウントはまだ記録していません。'
  if (mounts.changes_total > 0) return null
  const since = mounts.recorded_since
  return since && Date.parse(since) > Date.parse(from)
    ? `記録された変化はありません（記録は ${formatIsoInTimeZone(since, timeZone)} から）。`
    : '記録された変化はありません。'
}

type Props = {
  vcenterId: string
  entityMoid: string
  entityType: string | null
  from: string
  to: string
  timeZone: string
  /** 期間を取り直す間も、前の結果を出し続ける（自動更新。影響範囲と同じ）。偽なら「読み込み中…」にする。 */
  keepPrevious?: boolean
}

/**
 * 影響範囲の「マウントの変化」（Issue #562 の PR F1a）。起点がホストならデータストアごと、データストアなら
 * ホストごとに、期間中のマウントの変化を出す。開いたときだけ読む（影響範囲の表示の問い合わせを増やさない）。
 */
export function TimelineMountChanges({ entityType, ...props }: Props) {
  if (entityType !== 'HostSystem' && entityType !== 'Datastore') return null
  return <MountChanges {...props} byHost={entityType === 'HostSystem'} />
}

function MountChanges({ vcenterId, entityMoid, from, to, timeZone, keepPrevious = false, byHost }: Omit<Props, 'entityType'> & {
  byHost: boolean
}) {
  const [open, setOpen] = useState(false)
  const requestKey = JSON.stringify([vcenterId, entityMoid, byHost, from, to])
  const [fetched, setFetched] = useState<{ key: string; from: string; value: StorageMountsResponse | 'error' } | null>(null)
  const current = fetched?.key === requestKey
  const result = fetched && (current || (keepPrevious && fetched.value !== 'error')) ? fetched.value : null

  useEffect(() => {
    if (!open || current) return
    const controller = new AbortController()
    const { signal } = controller
    const target = byHost ? { host_moid: entityMoid } : { datastore_moid: entityMoid }
    void Promise.resolve().then(async () => {
      if (signal.aborted) return
      try {
        const value = await getStorageMounts({ vcenter_id: vcenterId, ...target, from, to }, signal)
        if (!signal.aborted) setFetched({ key: requestKey, from, value })
      } catch {
        if (!signal.aborted) setFetched({ key: requestKey, from, value: 'error' })
      }
    })
    return () => controller.abort()
  }, [open, current, requestKey, vcenterId, entityMoid, byHost, from, to])

  const loaded = result && result !== 'error' ? result : null
  // 前の結果を出し続ける間は、その結果の期間の始まりで説明する。
  const message = loaded && fetched && notice(loaded, fetched.from, timeZone)
  const shown = loaded && !message ? loaded.changes.slice(0, MOUNT_CHANGE_LIMIT) : []

  return (
    <details className="timeline-impact__changes timeline-impact__mounts" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{loaded?.status === 'ok' ? `マウントの変化（${loaded.changes_total} 件）` : 'マウントの変化'}</summary>
      {!result ? (
        open && <p className="hint">マウントの変化を読み込み中…</p>
      ) : result === 'error' ? (
        <p className="hint" role="status">マウントの変化を読み込めませんでした。</p>
      ) : message ? (
        <p className="hint">{message}</p>
      ) : (
        <ul>
          {shown.map((change) => {
            const name = byHost ? change.datastore_name : change.host_name
            return (
              <li key={change.id}>
                <time dateTime={change.observed_at}>{formatIsoInTimeZone(change.observed_at, timeZone)}</time>
                {'　'}{name ? `${name}: ` : ''}{mountChangeText(change)}
              </li>
            )
          })}
          {loaded && loaded.changes_total > shown.length && <li>ほか {loaded.changes_total - shown.length} 件</li>}
        </ul>
      )}
    </details>
  )
}
