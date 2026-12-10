import { useState } from 'react'
import { parseAlarmHistoryPage, type AlarmHistoryPage } from '../../api/schemas/alarmHistory'
import { useAlarmRequest } from './useAlarmRequest'

export type AlarmIntervalsScope = {
  vcenterId: string
  entityMoid: string | null
  /** 表示期間（UTC の ISO 8601）。API が受け付けない期間のときは null。 */
  period: { from: string; to: string } | null
  /** タイムラインの読み込みが終わるまで（期間と対象が確定するまで）は要求しない。 */
  loading: boolean
  active: boolean
  /**
   * 自動更新で期間だけが進んだ（vCenter・対象は同じ）とき。範囲が変わっても、届くまで前の結果を使い続ける
   * （帯と「手掛かりを探すアラーム」の選択欄を消さない。Issue #547）。
   */
  keepWhilePeriodAdvances?: boolean
  /**
   * 期間だけが進んだとき、``data`` そのものを届くまで前の期間の結果のままにする（対象の詳細画面の表）。
   * ``useAlarmRequest`` の ``retainKey`` に vCenter・対象を渡すので、進めた期間の取得に失敗しても前の結果を残す。
   */
  keepRowsWhilePeriodAdvances?: boolean
  /** 自分の時計で自動更新するか（既定は真）。対象の詳細画面はパネルが期間を進めるので偽 */
  autoRefresh?: boolean
}

/** 選択期間のアラーム区間の 1 ページ目のパス。要求しないときは null。 */
export function alarmHistoryPath({ vcenterId, entityMoid, period, loading, active }: Omit<AlarmIntervalsScope, 'keepWhilePeriodAdvances' | 'keepRowsWhilePeriodAdvances' | 'autoRefresh'>): string | null {
  if (!active || !period || loading) return null
  const params = new URLSearchParams({ from: period.from, to: period.to })
  if (vcenterId) params.set('vcenter_id', vcenterId)
  if (vcenterId && entityMoid) params.set('entity_moid', entityMoid)
  return `/api/alarms/history?${params}`
}

export type AlarmIntervalsState = {
  path: string | null
  /** 今のパスの 1 ページ目。読み込み中や失敗のときは null。 */
  data: AlarmHistoryPage | null
  error: boolean
  loading: boolean
  /**
   * グラフの帯に使う 1 ページ目。同じ範囲の読み直し（自動更新や「更新」）の間は前の結果を返し続け、
   * 帯がちらつかないようにする。範囲が変わったとき・要求しない状態・最初の読み込みの失敗では null にする。
   * 同じ範囲の取り直しの失敗では、前の結果を残す（``useAlarmRequest`` が ``data`` を残すため。Issue #553）。
   */
  lastData: AlarmHistoryPage | null
  /** 前の結果を残したまま取り直している最中か（``useAlarmRequest`` の値） */
  refreshing?: boolean
  /** 最後に成功した時刻（取り直しの失敗の文に使う） */
  lastSuccessAt?: string | null
  /** 同じ範囲で取り直す（「再試行」） */
  refresh?: () => void
}

/** 選択期間のアラーム区間の 1 ページ目を取る。表（AlarmHistory）とグラフの帯で同じ結果を使う。 */
export function useAlarmIntervals(scope: AlarmIntervalsScope, refreshRevision = 0): AlarmIntervalsState & {
  /** 選択欄に使う最後の成功応答。読み込み中や失敗でも選んだ区間を表示できる。 */
  lastArrivedData: AlarmHistoryPage | null
} {
  const path = alarmHistoryPath(scope)
  // 期間を除いた範囲（vCenter・対象）。自動更新で期間だけが進んだときは、これが同じなら前の結果を使い回す。
  const targetKey = JSON.stringify([scope.vcenterId, scope.vcenterId ? scope.entityMoid : null])
  const { data, error, loading, refreshing, lastSuccessAt, refresh } = useAlarmRequest(path, parseAlarmHistoryPage, refreshRevision, {
    retainKey: scope.keepRowsWhilePeriodAdvances ? targetKey : undefined,
    autoRefresh: scope.autoRefresh ?? true,
  })
  // 前の結果は、同じ範囲（期間・vCenter・対象）のときだけ使い回す。範囲が変わったら、
  // 新しいグラフに前の範囲の帯を重ねないよう、届くまで出さない
  const scopeKey = alarmHistoryPath({ ...scope, loading: false })
  const [last, setLast] = useState<{ key: string | null; target: string; data: AlarmHistoryPage } | null>(null)
  if (data && path !== null && last?.data !== data) setLast({ key: path, target: targetKey, data })
  const keepLast = scope.loading || (path !== null && loading)
  const sameScope = last !== null && (last.key === scopeKey || (scope.keepWhilePeriodAdvances === true && last.target === targetKey))
  const lastData = data ?? (keepLast && !error && sameScope ? last.data : null)
  return { path, data, error, loading, refreshing, lastSuccessAt, refresh, lastData, lastArrivedData: data ?? last?.data ?? null }
}
