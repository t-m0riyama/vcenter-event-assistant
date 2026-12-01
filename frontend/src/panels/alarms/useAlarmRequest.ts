import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { apiGet } from '../../api'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'

/** Scope-tagged state prevents a previous scope from appearing before effect cleanup. */
export function useAlarmRequest<T>(path: string | null, parse: (value: unknown) => T, refreshRevision = 0) {
  const [result, setResult] = useState<{ path: string; data: T | null; error: boolean; loading: boolean } | null>(null)
  const [revision, setRevision] = useState(0)
  const sequence = useRef(0)
  const refresh = useCallback(() => setRevision((n) => n + 1), [])
  const preferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = preferences?.autoRefreshEnabled ?? true
  const autoRefreshIntervalMinutes = preferences?.autoRefreshIntervalMinutes ?? 5
  useIntervalWhenEnabled(autoRefreshEnabled && path !== null, autoRefreshIntervalMinutes * 60_000, refresh)
  useEffect(() => {
    const id = ++sequence.current
    if (!path) return
    const controller = new AbortController()
    Promise.resolve().then(() => {
      if (id === sequence.current) setResult({ path, data: null, error: false, loading: true })
    })
    void apiGet<unknown>(path, controller.signal)
      .then(parse)
      .then((data) => {
        if (id === sequence.current) setResult({ path, data, error: false, loading: false })
      })
      .catch(() => {
        if (id === sequence.current && !controller.signal.aborted) {
          setResult({ path, data: null, error: true, loading: false })
        }
      })
    return () => {
      controller.abort()
      sequence.current = id + 1
    }
  }, [path, parse, revision, refreshRevision])
  const current = result?.path === path ? result : null
  return { data: current?.data ?? null, error: current?.error ?? false, loading: path !== null && (current?.loading ?? true), refresh }
}
