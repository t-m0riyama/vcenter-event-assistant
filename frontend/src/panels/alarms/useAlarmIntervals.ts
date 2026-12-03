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
}

/** 期間中のアラーム区間の 1 ページ目のパス。要求しないときは null。 */
export function alarmHistoryPath({ vcenterId, entityMoid, period, loading, active }: AlarmIntervalsScope): string | null {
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
   * グラフの帯に使う 1 ページ目。読み直しの間は前の結果を返し続け、帯がちらつかないようにする。
   * 要求しない状態（期間の誤りなど）や取得の失敗では null にする。
   */
  lastData: AlarmHistoryPage | null
}

/** 期間中のアラーム区間の 1 ページ目を取る。表（AlarmHistory）とグラフの帯で同じ結果を使う。 */
export function useAlarmIntervals(scope: AlarmIntervalsScope, refreshRevision = 0): AlarmIntervalsState {
  const path = alarmHistoryPath(scope)
  const { data, error, loading } = useAlarmRequest(path, parseAlarmHistoryPage, refreshRevision)
  const [last, setLast] = useState<AlarmHistoryPage | null>(null)
  // 描画中に前の結果を覚え直す（effect を挟むと、取得の直後に 1 回だけ古い帯が出る）
  if (data && data !== last) setLast(data)
  const keepLast = scope.loading || (path !== null && loading)
  const lastData = data ?? (keepLast && !error ? last : null)
  return { path, data, error, loading, lastData }
}
