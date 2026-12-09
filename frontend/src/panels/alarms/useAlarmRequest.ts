import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { apiGet } from '../../api'
import { usePageVisible } from '../../hooks/usePageVisible'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'

type RequestResult<T> = {
  path: string
  /** 前の結果を使い回す範囲（既定は ``path``。``retainKey`` を渡したときはその値） */
  retain: string
  data: T | null
  error: boolean
  /** 最初の読み込み（前の結果が無い）中か */
  loading: boolean
  /** 前の結果を残したまま取り直している最中か */
  refreshing: boolean
  /** 最後に成功した時刻（UTC の ISO 8601）。前の結果を残したまま失敗したときの文に使う */
  lastSuccessAt: string | null
}

/**
 * アラーム・実行中のタスクの取得（概要・タイムライン・対象の詳細画面で使う）。
 *
 * - 範囲の印（``path``）を付けた状態にし、前の範囲の結果が新しい範囲に一瞬出ないようにする。
 * - 同じ ``path`` の取り直し（タイマー、``refresh``、``refreshRevision``）では前の結果を残す。``loading`` は最初の
 *   読み込みだけ真にし、取り直し中は ``refreshing`` を真にする。取り直しの失敗でも前の結果を残し、``error`` を真にする
 *   （計画書 2026-12-08-entity-detail.md の 6.1.1。frontend.md の「一覧の状態」）。
 * - 自動更新は利用者の設定に従い、ページが隠れている間は止める。見えるようになったら、最後の取得から間隔が
 *   過ぎていれば 1 回だけ取り直す。``path`` が null（タブが隠れているなど）の間も止まる。
 *   ``autoRefresh: false`` なら自分の時計を持たない（対象の詳細画面は、パネルが期間と一緒に ``refreshRevision`` を進める）。
 * - ``retainKey`` を渡すと、``path`` が変わっても ``retainKey`` が同じなら前の結果を残したまま取り直す（期間だけが
 *   進んだときに表をちらつかせない。対象の詳細画面の期間のアラーム）。
 */
export function useAlarmRequest<T>(
  path: string | null,
  parse: (value: unknown) => T,
  refreshRevision = 0,
  { autoRefresh = true, retainKey }: { autoRefresh?: boolean; retainKey?: string } = {},
) {
  const retain = path === null ? null : retainKey ?? path
  const [result, setResult] = useState<RequestResult<T> | null>(null)
  const [revision, setRevision] = useState(0)
  const sequence = useRef(0)
  const latest = useRef<RequestResult<T> | null>(null)
  // 最後に要求を起こした時刻。自動更新の次の時刻をここから決める
  const lastRequestAt = useRef<number | null>(null)
  const refresh = useCallback(() => setRevision((n) => n + 1), [])
  const preferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = autoRefresh && (preferences?.autoRefreshEnabled ?? true)
  const intervalMs = (preferences?.autoRefreshIntervalMinutes ?? 5) * 60_000
  const visible = usePageVisible()

  useEffect(() => {
    const id = ++sequence.current
    if (!path || retain === null) return
    lastRequestAt.current = Date.now()
    const controller = new AbortController()
    const set = (next: RequestResult<T>) => {
      latest.current = next
      setResult(next)
    }
    Promise.resolve().then(() => {
      if (id !== sequence.current) return
      const previous = latest.current?.retain === retain ? latest.current : null
      if (previous?.data != null) set({ ...previous, refreshing: true })
      else set({ path, retain, data: null, error: false, loading: true, refreshing: false, lastSuccessAt: null })
    })
    void apiGet<unknown>(path, controller.signal)
      .then(parse)
      .then((data) => {
        if (id === sequence.current) {
          set({ path, retain, data, error: false, loading: false, refreshing: false, lastSuccessAt: new Date().toISOString() })
        }
      })
      .catch(() => {
        if (id === sequence.current && !controller.signal.aborted) {
          const previous = latest.current?.retain === retain ? latest.current : null
          set(previous?.data != null
            ? { ...previous, error: true, loading: false, refreshing: false }
            : { path, retain, data: null, error: true, loading: false, refreshing: false, lastSuccessAt: null })
        }
      })
    return () => {
      controller.abort()
      sequence.current = id + 1
    }
  }, [path, retain, parse, revision, refreshRevision])

  // 自動更新: 最後の要求から間隔が過ぎたら 1 回取り直す（要求を起こすたびに、この効果を張り直す）。
  // ページが隠れている間は張らない。見えるようになった時点で間隔が過ぎていれば、すぐに 1 回取り直す。
  const timerEnabled = autoRefreshEnabled && path !== null && visible && Number.isFinite(intervalMs) && intervalMs > 0
  useEffect(() => {
    if (!timerEnabled) return
    const since = lastRequestAt.current ?? Date.now()
    const id = window.setTimeout(refresh, Math.max(0, since + intervalMs - Date.now()))
    return () => clearTimeout(id)
  }, [timerEnabled, intervalMs, refresh, path, parse, revision, refreshRevision])

  const current = retain !== null && result?.retain === retain ? result : null
  return {
    data: current?.data ?? null,
    error: current?.error ?? false,
    loading: path !== null && (current?.loading ?? true),
    refreshing: current?.refreshing ?? false,
    lastSuccessAt: current?.lastSuccessAt ?? null,
    refresh,
  }
}
