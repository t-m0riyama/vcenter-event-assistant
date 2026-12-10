import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ingestAttention, NEW_ALERT_SEEN_KEY, NEW_ALERTS_SEEN_EVENT } from '../alerts/newAlertCount'
import { noticeFromAttention, showDesktopNotification } from '../alerts/newAlertNotice'
import type { AttentionStatus } from './useAttentionStatus'

/** 送った基準が今の記憶と違うときに続けて問い合わせ直す回数の上限（記憶が変わり続けても止まるように） */
const STALE_RETRY_LIMIT = 3

/**
 * 新しいアラートの件数（Issue #556）。attention の応答を受けるたびに、タイトルに出す件数を決める。
 *
 * 応答の基準が今の記憶と違えば（入った直後に、入る前に送った要求の応答が届いたなど）、件数は使わずに
 * 問い合わせ直す。概要か通知履歴のパネルが「見た」を記録したとき（同じタブのイベント、ほかのタブは
 * storage イベント）も、次の間隔を待たずに問い合わせ直す。
 *
 * `onOpen` を渡すと、まだ知らせていない行をデスクトップ通知でも知らせ（設定が有効で許可があるときだけ）、
 * 通知を押したときに行き先の URL の hash を渡す。
 *
 * @returns タイトルに出す件数
 */
export function useNewAlertCount({ response, refresh }: AttentionStatus, onOpen?: (hash: string) => void): number {
  const [count, setCount] = useState(0)
  const staleRetries = useRef(0)
  const openRef = useRef(onOpen)
  useLayoutEffect(() => {
    openRef.current = onOpen
  })

  useEffect(() => {
    if (response === null) return
    const result = ingestAttention(response.attention, response.query)
    if (result.stale) {
      if (staleRetries.current < STALE_RETRY_LIMIT) {
        staleRetries.current += 1
        refresh()
      }
      return
    }
    staleRetries.current = 0
    const open = openRef.current
    if (open) {
      const notice = noticeFromAttention(response.attention, result)
      if (notice !== null) showDesktopNotification(notice, (hash) => openRef.current?.(hash))
    }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 応答ごとに 1 回、外部の記憶と合わせる
    if (result.count !== null) setCount(result.count)
  }, [response, refresh])

  useEffect(() => {
    const onSeen = () => refresh()
    const onStorage = (event: StorageEvent) => {
      if (event.key === NEW_ALERT_SEEN_KEY || event.key === null) refresh()
    }
    window.addEventListener(NEW_ALERTS_SEEN_EVENT, onSeen)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener(NEW_ALERTS_SEEN_EVENT, onSeen)
      window.removeEventListener('storage', onStorage)
    }
  }, [refresh])

  return count
}

/** ページのタイトルの先頭に件数を付ける。0 件とアンマウントで元の題名に戻す。 */
export function useDocumentTitleCount(count: number): void {
  const original = useRef<string | null>(null)
  useEffect(() => {
    original.current ??= document.title
    const base = original.current
    document.title = count > 0 ? `(${count}) ${base}` : base
  }, [count])
  useEffect(() => () => {
    if (original.current !== null) document.title = original.current
  }, [])
}
