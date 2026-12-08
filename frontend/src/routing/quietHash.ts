/**
 * 画面の条件に合わせて URL のハッシュを書き換える（履歴は replace）。hashchange は起こさない。
 * happy-dom は replaceState でも hashchange を送るので、`isOwnEcho` で自分の書き換えの通知を見分ける
 * （`useTimelineViewController` の `lastHashWrite` と同じ考え方）。
 */
export function createQuietHashWriter() {
  let last: { oldURL: string; newURL: string } | null = null
  return {
    write(hash: string): void {
      if (window.location.hash === hash) return
      const oldURL = window.location.href
      const { pathname, search } = window.location
      window.history.replaceState(window.history.state, '', `${pathname}${search}${hash}`)
      last = { oldURL, newURL: window.location.href }
    },
    /** 通知が直前の自分の書き換えのものなら true（記録は 1 回で捨てる）。 */
    isOwnEcho(event: HashChangeEvent): boolean {
      const own = last !== null && last.oldURL === event.oldURL && last.newURL === event.newURL
      last = null
      return own
    },
  }
}
