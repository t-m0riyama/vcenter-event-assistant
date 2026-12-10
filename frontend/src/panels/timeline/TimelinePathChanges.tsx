import { useId, useState, type ReactNode } from 'react'

import { getStoragePaths } from '../../api/inventory'
import type { StoragePathsResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import { getCollectionFailureState } from '../../utils/collectionFailureState'
import { pathChangeText } from './pathChangeText'

/** 畳まずに出す件数。残りは「ほか n を表示」の折りたたみに入れる（欄を伸ばしすぎない）。 */
const SHOWN = 10

/** 記録の状態の注記（マウントの変化の欄と同じ規則。保存済みの値と変化は隠さない）。 */
function recordingNote(paths: StoragePathsResponse, time: (at: string) => string) {
  if (paths.status === 'disabled') {
    return paths.changes_total > 0 || paths.luns_total > 0
      ? 'LUN とパスの記録は無効です。無効にする前に記録した値と変化を出しています。'
      : 'LUN とパスの記録は無効です。'
  }
  if (paths.status === 'not_recorded' || !paths.first_success_at) return 'LUN とパスはまだ記録していません。'
  if (getCollectionFailureState(paths.last_success_at, paths.last_failure_at) === 'current') {
    return paths.last_success_at
      ? `LUN とパスの記録は失敗が続いています（最後の成功 ${time(paths.last_success_at)}）。その後の変化は反映していません。`
      : 'LUN とパスの記録は失敗が続いています。'
  }
  return null
}

/**
 * 新しさ。LUN とパスの一覧（full）の時刻と、パスの状態を確かめた時刻を分けて書く（light はパスの状態だけを
 * 確かめ、LUN・アダプターは full のときの値のため）。理由は推測で書かない。
 */
function freshnessNotes(paths: StoragePathsResponse, time: (at: string) => string): string[] {
  if (paths.status === 'not_recorded' || !paths.first_success_at) return []
  const notes: string[] = []
  const full = paths.full_read_at
  if (paths.full_status === 'ok' && full) notes.push(`LUN とパスの一覧（full）を最後に読んだ時刻: ${time(full)}`)
  else if (paths.full_status === 'delayed' && full) {
    notes.push(`LUN とパスの一覧（full）は ${time(full)} から読み直していません（full の間隔は ${Math.round(paths.full_interval_seconds / 60)} 分）。`)
  } else if (paths.full_status === 'skipped') {
    notes.push('このホストの LUN とパスの一覧（full）を読んだ時刻の記録がありません（記録の回で、接続中でメンテナンスモードでないと確かめられなかったホストは、時刻を消します）。出している値は、その前に読んだときのものです。')
  } else if (paths.full_status === 'not_read' && paths.status === 'ok') {
    // 消えたホストや vCenter の入れ替わりの後にも出る（過去の変化は残る）ので、「まだ読んでいない」と言い切らない。
    notes.push('このホストの LUN とパスの一覧（full）を読んだ記録は、今はありません。')
  }
  if (paths.paths_verified_at) {
    notes.push(`パスの状態を最後に確かめた時刻: ${time(paths.paths_verified_at)}（light はパスの状態だけを確かめます。LUN とアダプターは一覧（full）を読んだときのものです）`)
  }
  return notes
}

/**
 * LUN 1 個の行。パスの本数は、このホストのパスの記録を状態ごとに数えたもの。デバイス ID は影響範囲の LUN の
 * グループと同じ等幅で出し、ホストで区別するデバイスはそれと分かるように添える。
 */
function lunText(lun: StoragePathsResponse['luns'][number]): ReactNode {
  const states = Object.entries(lun.path_states)
  const parts = [states.length > 0 ? `パス ${states.map(([state, count]) => `${state} ${count}`).join('・')}` : 'パスの記録なし']
  if (lun.operational) parts.push(`動作状態 ${lun.operational.join(',') || '（なし）'}`)
  if (lun.policy) parts.push(`ポリシー ${lun.policy}`)
  return (
    <>
      <span className="timeline-impact__device">{lun.device_id}</span>
      {lun.host_scoped && '（このホストで区別するデバイス）'}: {parts.join('、')}
    </>
  )
}

/** 見出しと一覧。先頭の ``SHOWN`` 件だけを出し、残りは折りたたみに入れる（キーボードで開ける）。 */
function FoldedList({ heading, note, rows, unit, total }: {
  heading: string
  /** 見出しに添える注記（一覧の名前には入れない）。 */
  note?: string
  rows: readonly { key: string | number; label: ReactNode }[]
  /** 件数の単位（「件」「個」）。 */
  unit: string
  /** API の上限で切る前の数。 */
  total: number
}) {
  const headingId = useId()
  const rest = rows.slice(SHOWN)
  return (
    <>
      <p className="timeline-path-changes__heading">
        <span id={headingId}>{heading}</span>
        {note && <span className="timeline-path-changes__note">{note}</span>}
      </p>
      <ul aria-labelledby={headingId}>
        {rows.slice(0, SHOWN).map((row) => <li key={row.key}>{row.label}</li>)}
      </ul>
      {rest.length > 0 && (
        <details className="timeline-path-changes__more">
          <summary>ほか {rest.length} {unit}を表示</summary>
          <ul aria-label={`${heading}の残り`}>
            {rest.map((row) => <li key={row.key}>{row.label}</li>)}
          </ul>
        </details>
      )}
      {total > rows.length && (
        <p className="hint">ほか {total - rows.length} {unit}は一覧に出していません（一覧は {rows.length} {unit}まで）。</p>
      )}
    </>
  )
}

function PathsResult({ paths, from, timeZone }: { paths: StoragePathsResponse; from: string; timeZone: string }) {
  const time = (at: string) => formatIsoInTimeZone(at, timeZone)
  const note = recordingNote(paths, time)
  const lunsKnown = paths.full_status === 'ok' || paths.full_status === 'delayed'
  const since = paths.recorded_since
  return (
    <>
      {note && <p className="hint">{note}</p>}
      {freshnessNotes(paths, time).map((text) => <p key={text} className="hint">{text}</p>)}
      {paths.luns_total > 0 ? (
        <FoldedList
          heading={`今の LUN（${paths.luns_total} 件・パス ${paths.paths_total} 本）`}
          note="（表示中の期間ではなく、最新の記録の値）"
          rows={paths.luns.map((lun) => ({ key: `${lun.device_id}:${lun.host_scoped}`, label: lunText(lun) }))}
          unit="件"
          total={paths.luns_total}
        />
      ) : lunsKnown ? (
        // 一覧（full）を読めたホストだけ。読んでいない・時刻が無いときは「無い」と言わない。
        <p className="hint">最後に読んだ一覧（full）に、このホストの LUN はありませんでした。</p>
      ) : null}
      {paths.hidden_luns > 0 && (
        <p className="hint">デバイス ID が想定の形でない LUN が {paths.hidden_luns} 件あり、一覧に出していません。</p>
      )}
      {paths.hidden_path_names > 0 && (
        <p className="hint">今のパスのうち {paths.hidden_path_names} 本は、名前が vmhbaN:CN:TN:LN の形でないため、名前を出していません。</p>
      )}
      {paths.changes_total > 0 ? (
        <>
          <FoldedList
            heading={`期間中の変化（${paths.changes_total} 件）`}
            rows={paths.changes.map((change) => ({
              key: change.id,
              label: (
                <>
                  <time dateTime={change.observed_at}>{time(change.observed_at)}</time>
                  {'　'}{pathChangeText(change, paths.summary_over)}
                </>
              ),
            }))}
            unit="件"
            total={paths.changes_total}
          />
          {paths.hidden_change_names > 0 && (
            <p className="hint">
              表示中の変化のうち {paths.hidden_change_names} 件は、パスの名前が vmhbaN:CN:TN:LN の形でないため、名前を出していません（アダプターが vmhbaN の形ならアダプターで、そうでなければ「名前を出さないパス」と出しています）。
            </p>
          )}
          {paths.hidden_change_devices > 0 && (
            <p className="hint">
              表示中の変化のうち {paths.hidden_change_devices} 件は、デバイス ID が想定の形でないため、ID を出していません。
            </p>
          )}
        </>
      ) : paths.status === 'ok' && paths.first_success_at ? (
        <p className="hint">
          {since && Date.parse(since) > Date.parse(from)
            ? `この期間に記録された変化はありません（記録は ${time(since)} から）。`
            : 'この期間に記録された変化はありません。'}
        </p>
      ) : null}
    </>
  )
}

type Props = {
  vcenterId: string
  entityMoid: string
  entityType: string | null
  from: string
  to: string
  timeZone: string
  /** 期間を取り直す間も、前の結果を出し続ける（自動更新。マウントの変化と同じ）。 */
  keepPrevious?: boolean
}

/**
 * 影響範囲の「パスと LUN の変化」（Issue #562 の PR F2）。起点がホストのとき、LUN の今の値（パスの状態ごとの本数）と、
 * 期間中のパスと LUN の変化を出す。開いたときだけ読み、閉じて開き直したら読み直す。
 */
export function TimelinePathChanges({ entityType, ...props }: Props) {
  if (entityType !== 'HostSystem') return null
  return <PathChanges {...props} />
}

type Loaded = { key: string; from: string; value: StoragePathsResponse }

function PathChanges({ vcenterId, entityMoid, from, to, timeZone, keepPrevious = false }: Omit<Props, 'entityType'>) {
  const [open, setOpen] = useState(false)
  /** 開いた回数。閉じて開き直したら読み直す（取得の条件にだけ混ぜ、API には送らない）。 */
  const [opened, setOpened] = useState(0)
  const requestKey = JSON.stringify([vcenterId, entityMoid, from, to])
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const list = useListLoad(
    open
      ? {
          key: JSON.stringify([requestKey, opened]),
          fetch: (signal) => getStoragePaths({ vcenter_id: vcenterId, host_moid: entityMoid, from, to }, signal),
        }
      : null,
    {
      onData: (value) => { setLoaded({ key: requestKey, from, value }) },
      onClear: () => setLoaded(null),
    },
  )
  const current = loaded?.key === requestKey
  const shown = loaded && (current || keepPrevious) ? loaded : null

  return (
    <details
      className="timeline-impact__changes timeline-path-changes"
      onToggle={(e) => {
        // React は中の折りたたみ（「ほか n を表示」）の toggle もここへ伝える。この折りたたみの開閉だけを数える。
        if (e.target !== e.currentTarget) return
        const next = e.currentTarget.open
        setOpen(next)
        if (next) setOpened((count) => count + 1)
      }}
    >
      <summary>{current && loaded ? `パスと LUN の変化（${loaded.value.changes_total} 件）` : 'パスと LUN の変化'}</summary>
      {open && (
        <ListState
          list={list}
          noun="パスと LUN の変化"
          hasRows={shown !== null}
          timeZone={timeZone}
          empty={null}
          retryLabel="パスと LUN の変化を再試行"
        >
          {shown && <PathsResult paths={shown.value} from={shown.from} timeZone={timeZone} />}
        </ListState>
      )}
    </details>
  )
}
