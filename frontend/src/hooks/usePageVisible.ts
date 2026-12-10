import { useSyncExternalStore } from 'react'

function subscribe(onChange: () => void) {
  document.addEventListener('visibilitychange', onChange)
  return () => document.removeEventListener('visibilitychange', onChange)
}
const snapshot = () => document.visibilityState !== 'hidden'

/** ページ（ブラウザのタブ）が見えているか。`document.visibilityState` が `hidden` の間は偽。自動更新を止めるのに使う。 */
export function usePageVisible(): boolean {
  return useSyncExternalStore(subscribe, snapshot, () => true)
}
