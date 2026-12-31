import { useState } from 'react'

import { getEntityStateChanges, getEntityStates } from '../../api/inventory'
import type { EntityStateChangesResponse, EntityStatesResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { EntityPnicTable } from './EntityPnicTable'
import type { EntitySectionProps } from './entitySections'
import {
  carriedOverElementsNote,
  carriedOverNote,
  DISABLED_CHANGES_NOTE,
  ELEMENT_KEY_TITLES,
  elementHealth,
  ENTITY_STATE_READS,
  type EntityStateKind,
  type EntityStateReads,
  formatChange,
  formatStateValue,
  healthOf,
  LICENSE_ELSEWHERE_NOTE,
  NOT_RECORDED_CHANGES_NOTE,
  PNIC_CHANGES_SCOPE_NOTE,
  PNIC_NOT_RECORDED_CHANGES_NOTE,
  pnicChangesGap,
  recordingNotice,
  REMOVED_STATES_NOTE,
  stateBadge,
} from './entityStates'
import { useEntitySectionLoad } from './useEntitySectionLoad'

type StateItem = EntityStatesResponse['items'][number]

/** 1 本の要求の結果を、要求した鍵と一緒に持つ（対象・期間が変わったら古い結果を出さない）。 */
function useStateRead<T>(key: string | null, fetch: (signal: AbortSignal) => Promise<T>, refreshRevision: number) {
  const [state, setState] = useState<{ key: string; data: T } | null>(null)
  const list = useEntitySectionLoad<T>(
    key === null ? null : { key, fetch },
    { onData: (data) => setState({ key: key ?? '', data }), onClear: () => setState(null) },
    { refreshRevision },
  )
  return { list, data: state !== null && state.key === key ? state.data : null }
}

/** 印と値の文。印と同じ文（全体の状態の「異常」など）は重ねて書かない。 */
function StateValue({ item, timeZone, nowMs }: { item: Pick<StateItem, 'key' | 'value'>; timeZone: string; nowMs: number }) {
  const badge = stateBadge(item.key, item.value, nowMs)
  const text = formatStateValue(item.key, item.value, timeZone, nowMs)
  if (!badge) return <>{text}</>
  return <><span className={badge.badge}>{badge.label}</span>{badge.label === text ? null : ` ${text}`}</>
}

/**
 * 対象の詳細画面の「現在の状態」の区画（計画書 6.7、Issue #553 の PR G）。
 *
 * - 要素の無いキーの今の値（``entity-states``）、区画の期間の変化（``entity-state-changes``）を読む。ホストは、
 *   センサーとハードウェアの状態（``key`` を付けて別に読む）と、割り当てたライセンスも読む（読み方は
 *   ``ENTITY_STATE_READS`` の表で決める）。要求ごとに読み込みと失敗を分け、センサーが失敗しても今の値は出す。
 * - 収集の記録（無効・未収集・最後の収集の失敗）と、行ごとの持ち越しを分けて書く。
 * - 物理 NIC のリンク（``host.pnic``）は成否の記録が別なので、今の値と変化を別に読み、別の欄に出す（Issue #567）。
 * - パネルが期間を進めたら、前の結果を残したまま読み直す（``useEntitySectionLoad``）。
 */
export function EntityStateSection({
  vcenterId, moid, kind, period, refreshRevision, active, removedAt, reads: readsOverride,
}: EntitySectionProps & { reads?: EntityStateReads }) {
  const { timeZone } = useTimeZone()
  // 表に無い種類（クラスタなど）は何も読まない（ほかの種類の読み方を借りない）
  const reads = readsOverride ?? (kind !== null && Object.hasOwn(ENTITY_STATE_READS, kind) ? ENTITY_STATE_READS[kind as EntityStateKind] : null)
  // 今の一覧から消えた対象は読まない（関係の区画と同じ）
  const enabled = active && reads !== null && !removedAt
  // 期限の日数は、パネルが決めた期間の終わり（区画が値を読んだ時刻）で数える。区画は自分で時計を読まない（4.1）
  const nowMs = parseApiUtcInstantMs(period.to)
  const target = JSON.stringify([vcenterId, moid])
  const on = (suffix: string, wanted = true) => (enabled && wanted ? JSON.stringify([target, suffix]) : null)

  const states = useStateRead(on('plain'), (signal) => getEntityStates({ vcenter_id: vcenterId, entity_moid: moid }, signal), refreshRevision)
  // 条件の鍵に期間を入れない。パネルが期間を進めたら、前の一覧を残したまま読み直す（失敗しても前の一覧を残す）。
  // 取得は呼んだ描画の期間を読む。期間の種類を変えたときは、パネルが区画を作り直す（鍵 [vc, moid, range]）
  const changes = useStateRead(
    on('changes'),
    (signal) => getEntityStateChanges({ vcenter_id: vcenterId, entity_moid: moid, from: period.from, to: period.to }, signal),
    refreshRevision,
  )
  const sensor = useStateRead(
    on('host.sensor', reads?.elementKeys.includes('host.sensor')),
    (signal) => getEntityStates({ vcenter_id: vcenterId, entity_moid: moid, key: 'host.sensor' }, signal),
    refreshRevision,
  )
  const hardware = useStateRead(
    on('host.hardware_status', reads?.elementKeys.includes('host.hardware_status')),
    (signal) => getEntityStates({ vcenter_id: vcenterId, entity_moid: moid, key: 'host.hardware_status' }, signal),
    refreshRevision,
  )
  // ライセンスは vCenter 単位の対象（ServiceInstance）に載る。このホストの要素だけを引く（計画書 1.11・9 章の 22）
  const license = useStateRead(
    on('license', reads?.assignedLicense),
    (signal) => getEntityStates({ vcenter_id: vcenterId, entity_moid: 'ServiceInstance', key: 'vcenter.license', element: moid }, signal),
    refreshRevision,
  )
  const pnic = useStateRead(
    on('host.pnic', reads?.pnic),
    (signal) => getEntityStates({ vcenter_id: vcenterId, entity_moid: moid, key: 'host.pnic' }, signal),
    refreshRevision,
  )
  const pnicChanges = useStateRead(
    on('host.pnic changes', reads?.pnic),
    (signal) => getEntityStateChanges({ vcenter_id: vcenterId, entity_moid: moid, from: period.from, to: period.to, key: 'host.pnic' }, signal),
    refreshRevision,
  )

  if (reads === null) return null
  if (removedAt) {
    return <div className="entity-states"><p className="hint">{REMOVED_STATES_NOTE}</p></div>
  }

  const data = states.data
  const notice = data && recordingNotice(data, timeZone)
  // 収集を止めた環境でも、保存した値は出す（上の注記で、いつの値かを書く）
  const plainItems = data && data.status !== 'not_recorded' ? data.items : []
  // ライセンスは別の要求なので、今の値の要求が失敗しても、読めた行は出す
  const licenseItems = license.data?.items ?? []
  // 無効なら変化の欄は出さない（今の値の欄の 1 行で伝える）。無効かが分かるまでは出さず、今の値を取得できなければ変化だけ出す
  const showPnicChanges = pnicChanges.data?.status !== 'disabled' &&
    (pnic.data ? pnic.data.status !== 'disabled' : pnic.list.status === 'error')

  return (
    <div className="entity-states">
      <ListState list={states.list} noun="現在の状態" hasRows={data !== null} timeZone={timeZone} retryLabel="現在の状態を再試行" empty="">
        {data && (
          <>
            {notice && <p className="entity-states__notice" role="note">{notice}</p>}
            {data.status !== 'not_recorded' && plainItems.length === 0 && licenseItems.length === 0 && <p className="hint">記録した状態はありません。</p>}
          </>
        )}
      </ListState>
      {(plainItems.length > 0 || licenseItems.length > 0) && (
        <div className="table-scroll">
          <table className="table entity-states__table" aria-label="今の状態">
            <tbody>
              {plainItems.map((item) => (
                <tr key={`${item.key}/${item.element}`}>
                  <th scope="row">{item.key_label}</th>
                  <td>
                    <StateValue item={item} timeZone={timeZone} nowMs={nowMs} />
                    {item.carried_over && <span className="hint entity-states__carried">{carriedOverNote(item.verified_at, timeZone)}</span>}
                  </td>
                </tr>
              ))}
              {licenseItems.map((item) => (
                <tr key={`license/${item.element}`}>
                  <th scope="row">割り当てたライセンス</th>
                  <td>
                    <StateValue item={item} timeZone={timeZone} nowMs={nowMs} />
                    {item.carried_over && <span className="hint entity-states__carried">{carriedOverNote(item.verified_at, timeZone)}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {reads.assignedLicense
        ? license.list.status === 'error' && (
          <ListState list={license.list} noun="割り当てたライセンス" hasRows={false} timeZone={timeZone} retryLabel="ライセンスを再試行" empty="">{null}</ListState>
        )
        : kind === 'host' && <p className="hint">{LICENSE_ELSEWHERE_NOTE}</p>}
      {reads.elementKeys.length > 0 && (
        <div className="entity-states__elements">
          <ElementSummary title={ELEMENT_KEY_TITLES['host.sensor']} elementKey="host.sensor" read={sensor} timeZone={timeZone} />
          <ElementSummary title={ELEMENT_KEY_TITLES['host.hardware_status']} elementKey="host.hardware_status" read={hardware} timeZone={timeZone} />
        </div>
      )}
      {reads.pnic && <EntityPnicTable list={pnic.list} data={pnic.data} baseStatus={data?.status} timeZone={timeZone} />}
      <ChangeList read={changes} noun="状態の変化" notRecordedNote={NOT_RECORDED_CHANGES_NOTE} periodFrom={period.from} timeZone={timeZone} nowMs={nowMs} />
      {showPnicChanges && (
        <ChangeList
          read={pnicChanges}
          noun="物理 NIC のリンクの変化"
          notRecordedNote={PNIC_NOT_RECORDED_CHANGES_NOTE}
          scopeNote={PNIC_CHANGES_SCOPE_NOTE}
          // 読み直しに失敗した今の値は古いので、このホストを読めているかの根拠にしない
          gap={pnicChanges.data && pnicChangesGap(pnicChanges.data, pnic.list.status === 'error' ? null : pnic.data?.items ?? null, timeZone)}
          periodFrom={period.from}
          timeZone={timeZone}
          nowMs={nowMs}
        />
      )}
    </div>
  )
}

type Read<T> = ReturnType<typeof useStateRead<T>>

/** センサー・ハードウェアの状態の件数（健全性ごと）と、正常でない要素の表。0 件は事実だけを書く。 */
function ElementSummary({ title, elementKey, read, timeZone }: {
  title: string
  elementKey: 'host.sensor' | 'host.hardware_status'
  read: Read<EntityStatesResponse>
  timeZone: string
}) {
  // 収集を止めた環境でも、保存した要素は出す（未収集なら行は無い）
  const items = read.data?.items ?? []
  const counts = new Map<string, number>()
  for (const item of items) {
    const label = healthOf(elementHealth(elementKey, item.value)).label
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  const order = ['正常', '警告', '異常', '不明']
  const breakdown = [...counts].sort(([a], [b]) => order.indexOf(a) - order.indexOf(b)).map(([label, n]) => `${label} ${n}`).join('・')
  const abnormal = items.filter((item) => elementHealth(elementKey, item.value) !== 'green')
  // 収集の全体は成功しても、要素だけ前の値のことがある（収集の失敗の注記では覆えない）
  const carriedNote = carriedOverElementsNote(items, timeZone)
  return (
    <section className="entity-states__element" aria-label={title}>
      <ListState list={read.list} noun={title} hasRows={read.data !== null} timeZone={timeZone} retryLabel={`${title}を再試行`} empty="">
        {read.data && (
          items.length === 0
            ? <p className="hint">{`${title}の記録はありません。`}</p>
            : (
              <>
                <p className="entity-states__count">{`${title}: ${items.length} 件（${breakdown}）`}</p>
                {carriedNote && <p className="hint entity-states__carried">{carriedNote}</p>}
                {abnormal.length > 0 && (
                  <div className="table-scroll">
                  <table className="table entity-states__table" aria-label={`正常でない${title}`}>
                    <thead><tr><th>名前</th><th>{elementKey === 'host.sensor' ? '種類' : '分類'}</th><th>状態</th></tr></thead>
                    <tbody>
                      {abnormal.map((item) => {
                        const value = (item.value ?? {}) as Record<string, unknown>
                        const health = healthOf(elementHealth(elementKey, item.value))
                        return (
                          <tr key={item.element}>
                            <td>
                              <span>{String(value.name ?? item.element)}</span>
                              {/* 今の値の行と同じく、持ち越した要素は行ごとに確かめた時刻を添える */}
                              {item.carried_over && <span className="hint entity-states__carried">{carriedOverNote(item.verified_at, timeZone)}</span>}
                            </td>
                            <td className="entity-states__nowrap">{String((elementKey === 'host.sensor' ? value.type : value.category) ?? '—')}</td>
                            <td className="entity-states__nowrap"><span className={health.badge}>{health.label}</span></td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                  </div>
                )}
              </>
            )
        )}
      </ListState>
    </section>
  )
}

/** 変化の一覧でそのまま出す件数（新しい順の先頭）。残りは折りたたむ。 */
const INLINE_CHANGES = 20

/**
 * 期間の状態の変化。記録の始まりより前の期間を「変化なし」と書かない。新しい 20 件を出し、残りは折りたたむ。
 * 続き（200 件より後）は読まずに数だけ出す。``gap`` は、見ていない時間があることの注記
 * （あれば「変化はありません」と書かない）。``scopeNote`` は、変化に出ないものの注記。
 */
function ChangeList({ read, noun, notRecordedNote, scopeNote, gap = null, periodFrom, timeZone, nowMs }: {
  read: Read<EntityStateChangesResponse>
  noun: string
  notRecordedNote: string
  scopeNote?: string
  gap?: string | null
  periodFrom: string
  timeZone: string
  nowMs: number
}) {
  const data = read.data
  const since = data?.recorded_since ?? null
  const startsLater = since !== null && parseApiUtcInstantMs(since) > parseApiUtcInstantMs(periodFrom)
  const rows = (items: EntityStateChangesResponse['items']) => items.map((change) => (
    <li key={change.id}>
      <time dateTime={change.observed_at}>{formatIsoInTimeZone(change.observed_at, timeZone)}</time>
      {'　'}{formatChange(change, timeZone, nowMs)}
    </li>
  ))
  const title = `期間の${noun}`
  const older = data ? data.items.slice(INLINE_CHANGES) : []
  return (
    <section className="entity-states__changes" aria-label={title}>
      <h4 className="entity-states__subtitle">{title}</h4>
      <ListState list={read.list} noun={noun} hasRows={data !== null} timeZone={timeZone} retryLabel={`${noun}を再試行`} empty="">
        {data && data.status === 'not_recorded' && <p className="hint">{notRecordedNote}</p>}
        {data && data.status !== 'not_recorded' && since !== null && (
          <>
            {data.status === 'disabled' && <p className="hint">{DISABLED_CHANGES_NOTE}</p>}
            {startsLater && (
              <p className="hint">{`${noun}の記録は ${formatIsoInTimeZone(since, timeZone)} からです。それより前の変化は分かりません。`}</p>
            )}
            {scopeNote && <p className="hint">{scopeNote}</p>}
            {gap && <p className="hint">{gap}</p>}
            {data.items.length === 0
              ? !gap && <p className="hint">{`この期間に記録した${noun}はありません。`}</p>
              : (
                <>
                  <p className="hint">時刻は変化に気づいた観測の時刻です。実際の変化は、その前の観測との間に起きています。</p>
                  <ul className="entity-states__change-list" aria-label={title}>
                    {rows(data.items.slice(0, INLINE_CHANGES))}
                  </ul>
                  {older.length > 0 && (
                    <details className="entity-states__older">
                      <summary>{`古い変化 ${older.length} 件`}</summary>
                      <ul className="entity-states__change-list">{rows(older)}</ul>
                    </details>
                  )}
                  {data.total > data.items.length && <p className="hint">{`ほか ${data.total - data.items.length} 件（新しい ${data.items.length} 件だけを出しています）`}</p>}
                </>
              )}
          </>
        )}
      </ListState>
    </section>
  )
}
