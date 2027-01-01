import { useEffect, useId, useState } from 'react'

import { ApiError } from '../../api'
import { getInventoryConfigDiffs, type InventoryConfigDiffQuery } from '../../api/inventory'
import type { InventoryConfigDiffResponse } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { getCollectionFailureState } from '../../utils/collectionFailureState'
import { DVS_DIFFS_RESTARTED_NOTE, DVS_UNVERIFIED_NOTE, UNKNOWN_TYPE_NOTE, unrecordedTypeNote } from './configDiffTargets'
import { TimelineConfigDiffList } from './TimelineConfigDiffList'

type DiffResult = Pick<InventoryConfigDiffQuery, 'from' | 'to'> & ({ data: InventoryConfigDiffResponse } | { error: string })

/** 分散スイッチの記録の状態（Issue #567）。別に読んで記録するので、構成の全体の話に読めない文にする。差分の有無を言えるときは null。 */
function dvsStatusMessage({ status, disabled_by, last_success_at: success, last_failure_at: failure }: InventoryConfigDiffResponse, timeZone: string): string | null {
  if (status === 'disabled') {
    if (disabled_by === 'vcenter') return 'vCenter の接続が無効のため、分散スイッチの構成を記録していません。'
    return `分散スイッチの構成の記録は無効です${disabled_by ? `（${disabled_by}）` : ''}。`
  }
  if (status === 'not_recorded') return 'まだ分散スイッチの構成を読み取っていません。'
  if (!success || getCollectionFailureState(success, failure ?? null) !== 'current') return null
  return `分散スイッチの構成を読めていません。最後に読めたのは ${formatIsoInTimeZone(success, timeZone)} です。`
}

/** 記録していない種類の文。どの記録かは応答の `source` が確かなので、分散スイッチの記録では種類の名前を見ない。 */
function unrecordedNote({ source, target }: InventoryConfigDiffResponse): string | null {
  return source === 'dvs' ? null : unrecordedTypeNote(target.entity_type)
}

function statusMessage(result: DiffResult | null, timeZone: string): string | null {
  if (!result) return '構成の差分を読み込み中…'
  if ('error' in result) return result.error
  const { source, status, target, total } = result.data
  const dvsMessage = source === 'dvs' ? dvsStatusMessage(result.data, timeZone) : null
  if (dvsMessage) return dvsMessage
  const unrecorded = unrecordedNote(result.data)
  if (unrecorded) return unrecorded
  if (status === 'disabled') return '構成の差分の記録は無効です'
  if (status === 'not_recorded') return 'まだ構成を読み取っていません'
  if (total > 0) return null
  return target.entity_type === null ? UNKNOWN_TYPE_NOTE : 'この期間に観測した構成の差分はありません'
}

export function TimelineConfigDiffSection({ query, timeZone, showingSaved, quiet = false, headingLevel = 3 }: {
  query: InventoryConfigDiffQuery
  timeZone: string
  showingSaved: boolean
  /** 自動更新で期間だけが進んだ。取り直す間も「更新中…」を出さない（毎回読み上げない。Issue #547）。 */
  quiet?: boolean
  /** 見出しのレベル。対象の詳細画面では区画の見出し（h3）の下に置くので 4 にする（Issue #553）。 */
  headingLevel?: 3 | 4
}) {
  const { vcenter_id, entity_moid, from, to } = query
  const [result, setResult] = useState<DiffResult | null>(null)
  const headingId = useId()

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    // StrictMode の片付けが先に走った要求も送らない。
    void Promise.resolve().then(async () => {
      if (signal.aborted) return
      try {
        const response = await getInventoryConfigDiffs({ vcenter_id, entity_moid, from, to }, signal)
        if (!signal.aborted) setResult({ from, to, data: response })
      } catch (error) {
        if (!signal.aborted) {
          setResult({ from, to, error: error instanceof ApiError && error.status === 404
            ? 'この vCenter は登録されていません。'
            : '構成の差分を読み込めませんでした。' })
        }
      }
    })
    return () => controller.abort()
  }, [vcenter_id, entity_moid, from, to])

  // 同じ対象の期間を取り直す間は、直前の結果とその期間を使う。
  const updating = !quiet && result && (result.from !== from || result.to !== to)
  const displayed = result && 'data' in result ? result : null
  const data = displayed?.data
  const recordedSince = data?.recorded_since
  const recordsType = data !== undefined && unrecordedNote(data) === null
  const items = data ? [...data.items].sort((a, b) => {
    const timeOrder = parseApiUtcInstantMs(b.observed_at) - parseApiUtcInstantMs(a.observed_at)
    // API は UTC で返す。ミリ秒が同じ場合は小数秒の残りも比べる。
    const fractionOrder = Number(b.observed_at.match(/\.\d+/)?.[0] ?? 0) - Number(a.observed_at.match(/\.\d+/)?.[0] ?? 0)
    return timeOrder || fractionOrder || b.id - a.id
  }) : []

  return (
    <section className="timeline-config-diffs" aria-labelledby={headingId}>
      {headingLevel === 4
        ? <h4 id={headingId} className="timeline-section-title">構成の差分</h4>
        : <h3 id={headingId} className="timeline-section-title">構成の差分</h3>}
      <div className="timeline-config-diffs__content">
        <p className="hint timeline-config-diffs__status" role="status">{updating ? '構成の差分を更新中…' : statusMessage(result, timeZone)}</p>
        {data && displayed && (
          <>
            <p className="hint">{data.target.name}{showingSaved && '（現在残っている差分）'}</p>
            {data.status === 'not_recorded' && recordsType && (
              <p className="hint"><a href="#/settings/vcenters">設定の vCenter 一覧</a>で収集状態を確認できます。</p>
            )}
            {data.status === 'ok' && data.total === 0 && recordedSince && recordsType && data.target.entity_type !== null &&
              parseApiUtcInstantMs(displayed.from) < parseApiUtcInstantMs(recordedSince) && (
                <p className="hint">記録は <time dateTime={recordedSince}>{formatIsoInTimeZone(recordedSince, timeZone)}</time> から</p>
              )}
            {/* 差分か「差分はありません」を出すときだけ。無効・未記録・失敗中で 0 件なら、見比べる値が無い */}
            {data.source === 'dvs' && (items.length > 0 || dvsStatusMessage(data, timeZone) === null) && (
              <p className="hint">{DVS_UNVERIFIED_NOTE}</p>
            )}
            {data.source === 'dvs' && items.length > 0 && data.first_success_at === null && (
              <p className="hint">{DVS_DIFFS_RESTARTED_NOTE}</p>
            )}
            <TimelineConfigDiffList items={items} timeZone={timeZone} firstSuccessAt={data.first_success_at} />
            {items.length < data.total && <p className="hint">{data.total} 件のうち新しい {items.length} 件を出しています</p>}
            {items.length > 0 && (
              <p className="hint">変化の幅は、前の値を最後に確かめた時刻と、新しい値の観測の時刻で決まります。</p>
            )}
          </>
        )}
      </div>
    </section>
  )
}
