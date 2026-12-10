import { useCallback, useEffect, useRef, useState } from 'react'
import { attentionQuery } from '../alerts/newAlertCount'
import { apiGet } from '../api'
import { dashboardAttentionSchema, type DashboardAttention } from '../api/schemas'

/** ドットの更新間隔。attention API はカウント 2 つだけの軽量エンドポイント */
const ATTENTION_POLL_INTERVAL_MS = 60_000

/** 応答と、その要求に付けた基準（`attentionQuery()` の値）の組 */
export type AttentionResponse = { readonly attention: DashboardAttention; readonly query: string }

export type AttentionStatus = {
  readonly attention: DashboardAttention | null
  readonly response: AttentionResponse | null
  /** 次の間隔を待たずに問い合わせる */
  readonly refresh: () => void
}

/**
 * タブのアテンションドット用に軽量サマリを取得する。
 * マウント時に 1 回取得し、以後は固定間隔でポーリングする
 * （App は AppProviders の外側のため自動更新設定のコンテキストは使えない。
 * 異常の見落とし防止が目的なので、自動更新 OFF でも動く固定間隔とする）。
 * 補助情報のため取得失敗は無視する（エラーバナーは出さない）。
 *
 * 新しいアラートの件数（Issue #556）も同じ問い合わせに基準を付けて受け取る（通信を増やさない）。
 * ブラウザのタブが背面でも止めない（見ていない間に知らせるのが目的のため）。オフラインの間は送らない。
 * 要求には連番を付け、反映した最後の応答より前に送った要求の応答は捨てる（古い応答で記憶を戻さないため）。
 * 進行中の要求より新しい要求を送っても、先に届いた方は反映する（応答に間隔より長くかかっても止まらない）。
 */
export function useAttentionStatus(): AttentionStatus {
  const [response, setResponse] = useState<AttentionResponse | null>(null)
  const seqRef = useRef(0)
  const appliedSeqRef = useRef(0)

  const load = useCallback(async () => {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return
    seqRef.current += 1
    const seq = seqRef.current
    const query = attentionQuery()
    try {
      const raw = await apiGet<unknown>(`/api/dashboard/attention${query}`)
      const attention = dashboardAttentionSchema.parse(raw)
      if (seq <= appliedSeqRef.current) return
      appliedSeqRef.current = seq
      setResponse({ attention, query })
    } catch {
      // 補助表示のため無視（次回のポーリングで回復する）
    }
  }, [])

  const refresh = useCallback(() => {
    void load()
  }, [load])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount fetch
    void load()
    const id = window.setInterval(() => {
      void load()
    }, ATTENTION_POLL_INTERVAL_MS)
    // オフラインから戻ったら次の間隔を待たずに問い合わせる
    const onOnline = () => void load()
    window.addEventListener('online', onOnline)
    return () => {
      window.clearInterval(id)
      window.removeEventListener('online', onOnline)
    }
  }, [load])

  return { attention: response?.attention ?? null, response, refresh }
}
