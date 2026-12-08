import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * 調査の見出しが画面の上部に固定されているかを、見出しの前後に置いた 2 つの番兵の要素で判定する（Issue #546）。
 *
 * - 固定とするのは、見出しの下端の番兵が固定のタブの裏（画面の上）へ出たとき。見出しの全体の高さ分を
 *   スクロールしてから縮める。
 * - 固定を解くのは、見出しの上端の番兵が見えたとき（ページの上端に戻ったとき）だけ。
 *
 * 縮めると見出しの後ろの内容が上へ詰まり、ブラウザのスクロールの補正で位置が戻ることがある。
 * 固定と解除のきっかけを別の番兵にしてあるので、縮んだ分（全体の高さより小さい）だけ戻っても、
 * 上端の番兵は画面の上に残り、縮む→解ける→戻る を繰り返さない。
 * 番兵はタブの高さだけ上にずらして置く（CSS）。IntersectionObserver の root は画面のまま使う。
 *
 * 利用者が押して開いた状態（`pinned`）は、スクロールを続けても保ち、ページの上端に戻ったら解除する。
 * IntersectionObserver はしきい値をまたいだときだけ届くので、スクロールのたびには描き直さない。
 */
export function useStuckHeader(active: boolean) {
  const topSentinelRef = useRef<HTMLDivElement>(null)
  const bottomSentinelRef = useRef<HTMLDivElement>(null)
  const [state, setState] = useState({ stuck: false, pinned: false })

  useEffect(() => {
    const top = topSentinelRef.current
    const bottom = bottomSentinelRef.current
    if (!active || !top || !bottom || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.target === top && entry.isIntersecting) {
          setState((current) => (current.stuck || current.pinned ? { stuck: false, pinned: false } : current))
        } else if (entry.target === bottom && !entry.isIntersecting &&
          entry.boundingClientRect.top < (entry.rootBounds?.top ?? 0)) {
          setState((current) => (current.stuck ? current : { stuck: true, pinned: current.pinned }))
        }
      }
    })
    observer.observe(top)
    observer.observe(bottom)
    return () => {
      observer.disconnect()
      // タブを隠したら固定を解く（戻ったときは IntersectionObserver の最初の通知で判定し直す）。
      setState((current) => (current.stuck || current.pinned ? { stuck: false, pinned: false } : current))
    }
  }, [active])

  const togglePinned = useCallback(() => setState((current) => ({ ...current, pinned: !current.pinned })), [])

  return { topSentinelRef, bottomSentinelRef, stuck: active && state.stuck, pinned: active && state.stuck && state.pinned, togglePinned }
}
