import { useCallback, useContext, useEffect, useState } from 'react'

import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { usePageVisible } from '../../hooks/usePageVisible'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import type { EntityRangeKey } from '../../routing/entityHash'
import { TIMELINE_ROLLING_PRESETS } from '../../routing/timelineHash'

/** 区画が読む期間（UTC の ISO 8601）。 */
export type EntityPeriodRange = { readonly from: string; readonly to: string }

/** パネルが決めた期間と、決め直した回数（区画は ``revision`` が変わったら取り直す）。 */
export type EntityPeriod = EntityPeriodRange & { readonly revision: number }

/** ``now`` で終わる直近の ``range`` の期間。 */
export function entityPeriodOf(range: EntityRangeKey, now: number): EntityPeriodRange {
  const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.key === range) ?? TIMELINE_ROLLING_PRESETS[2]
  return { from: new Date(now - preset.durationMs).toISOString(), to: new Date(now).toISOString() }
}

/** 時計を読む（描画の中で直接 ``Date.now`` を呼ばないよう、状態を決める関数の中から呼ぶ）。 */
const clock = () => Date.now()

type State = { readonly key: string | null; readonly shown: boolean; readonly period: EntityPeriod }

/**
 * 対象の詳細画面の期間（計画書 2026-12-08-entity-detail.md の 4.1）。パネルで 1 回だけ決め、すべての区画に同じ値を渡す
 * （区画ごとに時刻を読むと数 ms ずれる）。
 *
 * 決め直すとき:
 * - 対象か期間の種類が変わったとき（``scopeKey`` が変わる）。
 * - 詳細画面が再び見えるようになったとき（パネルの ``active`` かページの表示が偽から真になった）。描画の中で決め直すので、
 *   区画は表示に戻った描画で、進めた期間を受け取る（前の期間で 1 回読んでから読み直す、という二重の要求をしない）。
 * - 自動更新の間隔ごと（利用者の設定に従い、見えている間だけ）。アラームの区画は自分の時計を持たず、これで取り直す。
 */
export function useEntityPeriod({ scopeKey, range, active }: {
  scopeKey: string | null
  range: EntityRangeKey
  active: boolean
}): EntityPeriod {
  const visible = usePageVisible()
  const shown = active && visible
  const preferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = preferences?.autoRefreshEnabled ?? true
  const intervalMs = (preferences?.autoRefreshIntervalMinutes ?? 5) * 60_000

  const [state, setState] = useState<State>(() => ({ key: scopeKey, shown, period: { ...entityPeriodOf(range, clock()), revision: 0 } }))
  let current = state
  if (state.key !== scopeKey || state.shown !== shown) {
    const advance = state.key !== scopeKey || shown
    current = {
      key: scopeKey,
      shown,
      period: advance ? { ...entityPeriodOf(range, clock()), revision: state.period.revision + 1 } : state.period,
    }
    setState(current)
  }

  const advance = useCallback(() => {
    setState((old) => ({ ...old, period: { ...entityPeriodOf(range, clock()), revision: old.period.revision + 1 } }))
  }, [range])
  const timerEnabled = autoRefreshEnabled && shown && scopeKey !== null && Number.isFinite(intervalMs) && intervalMs > 0
  const lastAdvancedAt = parseApiUtcInstantMs(current.period.to)
  useEffect(() => {
    if (!timerEnabled) return
    const id = window.setTimeout(advance, Math.max(0, lastAdvancedAt + intervalMs - clock()))
    return () => clearTimeout(id)
  }, [timerEnabled, intervalMs, lastAdvancedAt, advance])

  return current.period
}
