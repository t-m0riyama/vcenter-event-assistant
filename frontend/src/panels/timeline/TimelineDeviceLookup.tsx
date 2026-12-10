import { useId, useState, type ReactNode } from 'react'

import { getStorageDeviceLookup } from '../../api/inventory'
import type { StorageDeviceLookupResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useListLoad } from '../../hooks/useListLoad'

const SUMMARY = 'このデバイスのデータストアと VM'
/** 畳まずに出す件数。残りは「ほか n 件を表示」の折りたたみに入れる（カードを伸ばしすぎない）。 */
const SHOWN = 10

/** データストアを引けなかったときの文（事実だけ。理由は推測しない）。引けたときは null。 */
function datastoreNote(lookup: StorageDeviceLookupResponse, time: (at: string) => string) {
  switch (lookup.datastore_status) {
    case 'not_recorded':
      return lookup.datastores_recorded_since
        ? `この時点では、データストアと LUN の対応をまだ記録していません（記録は ${time(lookup.datastores_recorded_since)} から）。`
        : 'データストアと LUN の対応は、まだ記録していません。'
    case 'unknown_device':
      return 'この時点で、このデバイスが載っているデータストアの記録はありません。'
    case 'host_required':
      return 'このデバイスはホストごとに区別して記録しています。検知のホストが分からないため、データストアを引けません。'
    case 'stale':
      if (lookup.datastores.length === 0) {
        // 対応の行が無くても、記録が止まっていたので「無い」とは言えない（API は VM も照会しない）。
        return lookup.datastores_last_success_at
          ? `記録が止まっていたため、この時点でこのデバイスが載っていたデータストアは分かりません（最後の成功 ${time(lookup.datastores_last_success_at)}）。`
          : '記録が止まっていたため、この時点でこのデバイスが載っていたデータストアは分かりません。'
      }
      return lookup.datastores_last_success_at
        ? `この時点では、データストアと LUN の対応の記録が止まっていました（最後の成功 ${time(lookup.datastores_last_success_at)}）。その時点までの記録を出しています。`
        : 'この時点では、データストアと LUN の対応の記録が止まっていました。その時点までの記録を出しています。'
    default:
      return null
  }
}

function vmNote(lookup: StorageDeviceLookupResponse, time: (at: string) => string) {
  if (lookup.vm_status === 'not_recorded') {
    return lookup.vms_recorded_since
      ? `この時点では、VM とデータストアの関係をまだ記録していません（記録は ${time(lookup.vms_recorded_since)} から）。`
      : 'VM とデータストアの関係は、まだ記録していません。'
  }
  if (lookup.vm_status === 'stale') {
    return 'この時点では、VM とデータストアの関係の記録が止まっていました。その時点までの記録を出しています。'
  }
  return null
}

/** 見出しと一覧。先頭の ``SHOWN`` 件だけを出し、残りは折りたたみに入れる（キーボードで開ける）。 */
function FoldedList<T>({ heading, items, render }: {
  heading: string
  items: readonly T[]
  render: (item: T) => { key: string; label: ReactNode }
}) {
  const headingId = useId()
  const rows = items.map(render)
  const rest = rows.slice(SHOWN)
  return (
    <>
      <p className="timeline-device-lookup__heading" id={headingId}>{heading}</p>
      <ul aria-labelledby={headingId}>
        {rows.slice(0, SHOWN).map((row) => <li key={row.key}>{row.label}</li>)}
      </ul>
      {rest.length > 0 && (
        <details className="timeline-device-lookup__more">
          <summary>ほか {rest.length} 件を表示</summary>
          <ul aria-label={`${heading}の残り`}>
            {rest.map((row) => <li key={row.key}>{row.label}</li>)}
          </ul>
        </details>
      )}
    </>
  )
}

function LookupResult({ lookup, filtered, timeZone }: {
  lookup: StorageDeviceLookupResponse
  filtered: boolean
  timeZone: string
}) {
  const time = (at: string) => formatIsoInTimeZone(at, timeZone)
  const note = datastoreNote(lookup, time)
  // データストアが 0 件なら、API は VM を照会していない。VM の欄（「VM の記録はありません」を含む）は出さない。
  const found = (lookup.datastore_status === 'ok' || lookup.datastore_status === 'stale') && lookup.datastores.length > 0
  const vmText = found ? vmNote(lookup, time) : null
  const vms = lookup.vms
  return (
    <>
      {note && <p className="hint">{note}</p>}
      {found && (
        <>
          <FoldedList
            heading={`データストア（${lookup.datastores.length} 件）`}
            items={lookup.datastores}
            render={(datastore) => ({
              key: `${datastore.moid}:${datastore.scope}`,
              label: `${datastore.name ?? datastore.moid}${datastore.scope === 'local' ? '（検知のホストで区別するデバイス）' : ''}`,
            })}
          />
          {vmText && <p className="hint">{vmText}</p>}
          {lookup.vm_status !== 'not_recorded' && (
            vms.total > 0 ? (
              <>
                <FoldedList
                  heading={`${filtered ? 'このホストの VM' : 'VM'}（${vms.total} 件）`}
                  items={vms.items}
                  render={(vm) => ({ key: vm.moid, label: vm.name ?? vm.moid })}
                />
                {vms.total > vms.items.length && (
                  <p className="hint">ほか {vms.total - vms.items.length} 件は一覧に出していません（一覧は {vms.items.length} 件まで）。</p>
                )}
              </>
            ) : (
              <p className="hint">
                {lookup.vm_status === 'stale'
                  ? '残っている記録では、これらのデータストアを使う VM はありません。'
                  : 'この時点で、これらのデータストアを使う VM の記録はありません。'}
              </p>
            )
          )}
        </>
      )}
      <p className="timeline-highlights__meta">
        時点: {time(lookup.at)}（検知の最初の時刻。イベントの時刻は vCenter の時計、記録の時刻はアプリの時計です）
      </p>
    </>
  )
}

type Props = {
  vcenterId: string
  /** 検知のデバイス ID（表記のまま渡す。サーバーが小文字にして照会する）。 */
  deviceId: string
  /** 照会の時点（検知の最初の時刻）。 */
  at: string
  /** 検知のホスト。分かるときはそのホストで区別するデバイスも引き、VM をそのホストの VM に絞る。 */
  hostMoid: string | null
  timeZone: string
  /** 開閉の summary の説明（同じカードの「説明」の summary と同じ。どの検知の照会か読み上げで分かるように）。 */
  describedBy?: string
}

/**
 * PDL の照会（Issue #562 の PR F1b）。検知のカードの折りたたみで、検知の時点にデバイスが載っていた
 * データストアと、それを使う VM を出す。開いたときだけ読み、閉じて開き直したら読み直す。
 */
export function TimelineDeviceLookup({ vcenterId, deviceId, at, hostMoid, timeZone, describedBy }: Props) {
  const [open, setOpen] = useState(false)
  const [opened, setOpened] = useState(0)
  const [loaded, setLoaded] = useState<StorageDeviceLookupResponse | null>(null)
  const list = useListLoad(
    open
      ? {
          key: JSON.stringify([vcenterId, deviceId, at, hostMoid, opened]),
          fetch: (signal) => getStorageDeviceLookup({
            vcenter_id: vcenterId, device_id: deviceId, at, ...(hostMoid ? { host_moid: hostMoid } : {}),
          }, signal),
        }
      : null,
    {
      onData: (value) => setLoaded(value),
      onClear: () => setLoaded(null),
    },
  )

  return (
    <details
      className="timeline-device-lookup"
      onToggle={(e) => {
        // React は中の折りたたみ（「ほか n 件を表示」）の toggle もここへ伝える。この折りたたみの開閉だけを数える。
        if (e.target !== e.currentTarget) return
        const next = e.currentTarget.open
        setOpen(next)
        if (next) setOpened((count) => count + 1)
      }}
    >
      <summary aria-describedby={describedBy}>{SUMMARY}</summary>
      {open && (
        <ListState
          list={list}
          noun="データストアと VM"
          hasRows={loaded !== null}
          timeZone={timeZone}
          empty={null}
          retryLabel={`データストアと VM を再試行（${deviceId}）`}
        >
          {loaded && <LookupResult lookup={loaded} filtered={hostMoid !== null} timeZone={timeZone} />}
        </ListState>
      )}
    </details>
  )
}
