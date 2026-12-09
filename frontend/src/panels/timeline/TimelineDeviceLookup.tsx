import { useState } from 'react'

import { getStorageDeviceLookup } from '../../api/inventory'
import type { StorageDeviceLookupResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useListLoad } from '../../hooks/useListLoad'

const SUMMARY = 'このデバイスのデータストアと VM'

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

function LookupResult({ lookup, filtered, timeZone }: {
  lookup: StorageDeviceLookupResponse
  filtered: boolean
  timeZone: string
}) {
  const time = (at: string) => formatIsoInTimeZone(at, timeZone)
  const note = datastoreNote(lookup, time)
  const found = lookup.datastore_status === 'ok' || lookup.datastore_status === 'stale'
  const vmText = found ? vmNote(lookup, time) : null
  const vms = lookup.vms
  return (
    <>
      {note && <p className="hint">{note}</p>}
      {found && (
        <>
          <p className="timeline-device-lookup__heading">データストア（{lookup.datastores.length} 件）</p>
          <ul>
            {lookup.datastores.map((datastore) => (
              <li key={`${datastore.moid}:${datastore.scope}`}>
                {datastore.name ?? datastore.moid}
                {datastore.scope === 'local' ? '（検知のホストで区別するデバイス）' : ''}
              </li>
            ))}
          </ul>
          {vmText && <p className="hint">{vmText}</p>}
          {lookup.vm_status !== 'not_recorded' && (
            vms.total > 0 ? (
              <>
                <p className="timeline-device-lookup__heading">{filtered ? 'このホストの VM' : 'VM'}（{vms.total} 件）</p>
                <ul>
                  {vms.items.map((vm) => <li key={vm.moid}>{vm.name ?? vm.moid}</li>)}
                </ul>
                {vms.total > vms.items.length && <p className="hint">ほか {vms.total - vms.items.length} 件</p>}
              </>
            ) : (
              <p className="hint">この時点で、これらのデータストアを使う VM の記録はありません。</p>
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
}

/**
 * PDL の照会（Issue #562 の PR F1b）。検知のカードの折りたたみで、検知の時点にデバイスが載っていた
 * データストアと、それを使う VM を出す。開いたときだけ読み、閉じて開き直したら読み直す。
 */
export function TimelineDeviceLookup({ vcenterId, deviceId, at, hostMoid, timeZone }: Props) {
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
        const next = e.currentTarget.open
        setOpen(next)
        if (next) setOpened((count) => count + 1)
      }}
    >
      <summary>{SUMMARY}</summary>
      {open && (
        <ListState
          list={list}
          noun="データストアと VM"
          hasRows={loaded !== null}
          timeZone={timeZone}
          empty={null}
          retryLabel="データストアと VM を再試行"
        >
          {loaded && <LookupResult lookup={loaded} filtered={hostMoid !== null} timeZone={timeZone} />}
        </ListState>
      )}
    </details>
  )
}
