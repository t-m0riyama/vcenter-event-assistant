import { useState } from 'react'

import { getStorageMounts } from '../../api/inventory'
import type { StorageMountsResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import { getCollectionFailureState } from '../../utils/collectionFailureState'
import { mountChangeText } from './mountChangeText'

/** 一覧に出す変化の上限。超えた分は件数で出す（API は新しい順に 200 件まで返す）。 */
const MOUNT_CHANGE_LIMIT = 50

/**
 * 記録の状態の注記。変化があっても無くても、記録が無効・未記録・失敗が続いているときは添える（構成の差分の欄と
 * 同じく、保存済みの変化は隠さない）。
 */
function recordingNote(mounts: StorageMountsResponse, timeZone: string) {
  const time = (at: string) => formatIsoInTimeZone(at, timeZone)
  if (mounts.status === 'disabled') {
    return mounts.changes_total > 0
      ? 'マウントの記録は無効です。無効にする前に記録した変化を出しています。'
      : 'マウントの記録は無効です。'
  }
  if (mounts.status === 'not_recorded' || !mounts.first_success_at) return 'マウントはまだ記録していません。'
  if (getCollectionFailureState(mounts.last_success_at, mounts.last_failure_at) === 'current') {
    return mounts.last_success_at
      ? `マウントの記録は失敗が続いています（最後の成功 ${time(mounts.last_success_at)}）。その後の変化は反映していません。`
      : 'マウントの記録は失敗が続いています。'
  }
  return null
}

/** 変化が 0 件のときの文。記録を始める前の期間を含むときは、記録の始まりを添える。 */
function emptyText(mounts: StorageMountsResponse, from: string, timeZone: string) {
  if (mounts.status === 'not_recorded' || !mounts.first_success_at) return '記録された変化はありません。'
  const since = mounts.recorded_since
  return since && Date.parse(since) > Date.parse(from)
    ? `この期間に記録された変化はありません（記録は ${formatIsoInTimeZone(since, timeZone)} から）。`
    : 'この期間に記録された変化はありません。'
}

type Props = {
  vcenterId: string
  entityMoid: string
  entityType: string | null
  from: string
  to: string
  timeZone: string
  /** 期間を取り直す間も、前の結果を出し続ける（自動更新。影響範囲と同じ）。偽なら読み込み中にする。 */
  keepPrevious?: boolean
}

/**
 * 影響範囲の「マウントの変化」（Issue #562 の PR F1a）。起点がホストならデータストアごと、データストアなら
 * ホストごとに、期間中のマウントの変化を出す。開いたときだけ読み（影響範囲の表示の問い合わせを増やさない）、
 * 閉じて開き直したら読み直す。
 */
export function TimelineMountChanges({ entityType, ...props }: Props) {
  if (entityType !== 'HostSystem' && entityType !== 'Datastore') return null
  return <MountChanges {...props} byHost={entityType === 'HostSystem'} />
}

type Loaded = { key: string; from: string; value: StorageMountsResponse }

function MountChanges({ vcenterId, entityMoid, from, to, timeZone, keepPrevious = false, byHost }: Omit<Props, 'entityType'> & {
  byHost: boolean
}) {
  const [open, setOpen] = useState(false)
  /** 開いた回数。閉じて開き直したら読み直す（取得の条件にだけ混ぜ、API には送らない）。 */
  const [opened, setOpened] = useState(0)
  const requestKey = JSON.stringify([vcenterId, entityMoid, byHost, from, to])
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const target = byHost ? { host_moid: entityMoid } : { datastore_moid: entityMoid }
  const list = useListLoad(
    open
      ? {
          key: JSON.stringify([requestKey, opened]),
          fetch: (signal) => getStorageMounts({ vcenter_id: vcenterId, ...target, from, to }, signal),
        }
      : null,
    {
      onData: (value) => { setLoaded({ key: requestKey, from, value }) },
      onClear: () => setLoaded(null),
    },
  )

  const current = loaded?.key === requestKey
  // 別の期間の結果は、自動更新の間だけ出し続ける（利用者が期間を替えたときは読み込み中にする）。
  const shownResult = loaded && (current || keepPrevious) ? loaded : null
  const mounts = shownResult?.value ?? null
  const changes = mounts ? mounts.changes.slice(0, MOUNT_CHANGE_LIMIT) : []
  const note = mounts && recordingNote(mounts, timeZone)
  const unreachable = mounts ? mounts.mounts.filter((m) => m.mounted === true && m.accessible === false).length : 0
  const partial = mounts !== null && mounts.mounts_total > mounts.mounts.length

  return (
    <details
      className="timeline-impact__changes timeline-impact__mounts"
      onToggle={(e) => {
        const next = e.currentTarget.open
        setOpen(next)
        if (next) setOpened((count) => count + 1)
      }}
    >
      {/* 件数は、いまの期間で読んだ結果があるときだけ出す（閉じている間に期間が進んだら古い件数を出さない）。 */}
      <summary>{current && loaded ? `マウントの変化（${loaded.value.changes_total} 件）` : 'マウントの変化'}</summary>
      {open && (
        <ListState
          list={list}
          noun="マウントの変化"
          hasRows={mounts !== null}
          timeZone={timeZone}
          empty={null}
          retryLabel="マウントの変化を再試行"
        >
          {mounts && shownResult && (
            <>
              {note && <p className="hint">{note}</p>}
              {unreachable > 0 && (
                <p className="hint">
                  最新の記録で届かないマウント: {unreachable} 件{partial ? '以上' : ''}（表示中の期間ではなく、いまの状態）
                </p>
              )}
              {mounts.changes_total > 0 ? (
                <ul>
                  {changes.map((change) => {
                    const name = byHost ? change.datastore_name : change.host_name
                    return (
                      <li key={change.id}>
                        <time dateTime={change.observed_at}>{formatIsoInTimeZone(change.observed_at, timeZone)}</time>
                        {'　'}{name ? `${name}: ` : ''}{mountChangeText(change)}
                      </li>
                    )
                  })}
                  {mounts.changes_total > changes.length && <li>ほか {mounts.changes_total - changes.length} 件</li>}
                </ul>
              ) : (
                <p className="hint">{emptyText(mounts, shownResult.from, timeZone)}</p>
              )}
            </>
          )}
        </ListState>
      )}
    </details>
  )
}
