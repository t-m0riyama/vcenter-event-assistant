import { useEffect, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { postIncidentTimelineAlarmClues } from '../../api/incidentTimelineAlarmClues'
import type { IncidentTimelineViewRequest } from '../../api/schemas'
import {
  pickAlarmClueConditions,
  type IncidentTimelineAlarmClues,
  type IncidentTimelineAlarmCluesRequest,
} from '../../api/schemas/incidentTimelineAlarmClues'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

export function alarmClueWindowEndsNow({ to_utc, anchor_utc }: IncidentTimelineAlarmClues): boolean {
  // API は窓の端を秒に切り捨てる。発生時刻に小数秒があっても同じ精度で比較する。
  const fullEnd = Math.floor(parseApiUtcInstantMs(anchor_utc) / 1000) * 1000 + 30 * 60_000
  return parseApiUtcInstantMs(to_utc) < fullEnd
}

type Result =
  | { status: 'ready'; clues: IncidentTimelineAlarmClues }
  | { status: 'busy' }
  | { status: 'error'; message: string }

function toError(error: unknown): Result {
  if (error instanceof ApiError) {
    if (error.status === 503) return { status: 'busy' }
    if (error.status === 404) return { status: 'error', message: '対象のアラーム区間が見つかりません。' }
    if (error.status === 422) return { status: 'error', message: error.message }
  }
  return { status: 'error', message: 'アラームの手掛かりを読み込めませんでした。' }
}

export function useAlarmClues(
  alarmIntervalId: string | null,
  loadedRequest: IncidentTimelineViewRequest | null,
  timelineLoading: boolean,
) {
  // 送る値だけを鍵にする。区間や本体の応答のオブジェクトは読み直しで入れ替わる。
  const key = alarmIntervalId && loadedRequest ? JSON.stringify({
    alarm_interval_id: alarmIntervalId,
    ...pickAlarmClueConditions(loadedRequest),
  } satisfies IncidentTimelineAlarmCluesRequest) : null

  const cache = useRef(new Map<string, IncidentTimelineAlarmClues>())
  const [attempt, setAttempt] = useState<{ key: string | null; result: Result | null }>({ key, result: null })
  if (attempt.key !== key) setAttempt({ key, result: null })
  const result = attempt.key === key ? attempt.result : null

  useEffect(() => {
    if (!key || timelineLoading || result) return
    const abort = new AbortController()
    const load = async () => {
      const cached = cache.current.get(key)
      if (cached) return cached
      return postIncidentTimelineAlarmClues(JSON.parse(key) as IncidentTimelineAlarmCluesRequest, abort.signal)
    }
    void load().then((clues) => {
      if (abort.signal.aborted) return
      if (!alarmClueWindowEndsNow(clues)) cache.current.set(key, clues)
      setAttempt({ key, result: { status: 'ready', clues } })
    }, (error: unknown) => {
      if (!abort.signal.aborted) setAttempt({ key, result: toError(error) })
    })
    return () => abort.abort()
  }, [key, result, timelineLoading])

  return { result, reload: () => setAttempt({ key, result: null }) }
}
