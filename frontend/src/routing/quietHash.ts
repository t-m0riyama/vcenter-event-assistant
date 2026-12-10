import { parseAppHash } from './appHashRouting'

/** hashchange の URL からハッシュを取り出す（ハッシュが無ければ概要）。読めなければ null。 */
export function hashOfUrl(url: string): string | null {
  try {
    return new URL(url).hash || '#/summary'
  } catch {
    return null
  }
}

// 利用者が明示的に選んで開いた URL（横断検索の候補）。次の hashchange でその URL に来たら、詳細画面からの戻りと見なさない
let explicitHash: string | null = null

/**
 * 横断検索の候補のように、利用者が明示的に選んだ URL を開いたときに、ハッシュを書き換えたあとの
 * `window.location.hash` を渡す。詳細画面から、入る前と同じ URL を選んだときも、戻りではなく開き直しとして取り込ませる。
 */
export function markExplicitNavigation(hash: string): void {
  explicitHash = hash
}

/**
 * 画面の条件に合わせて URL のハッシュを書き換え（履歴は replace）、最後に自分で書いたハッシュを覚える。
 *
 * 「タイムラインの条件を使う」（Issue #549）で写した条件を URL に書くと、別の画面へ移ってブラウザの「戻る」で
 * 戻ったときに、その URL を相関リンクとして読み直し、写したあとに入れたほかの絞り込みを消してしまう。
 * また happy-dom は replaceState でも hashchange を送る。どちらも `isOwnHash()` で見分けて取り込まない。
 *
 * - 自分で書いた URL と同じハッシュに戻ったときは、画面はすでにその条件（＋あとから入れた絞り込み）なので取り込まない。
 * - ほかの URL を取り込んだら `forget()` を呼ぶ。そのあとに書いた URL へ戻ったときは、今の画面の条件ではないので取り込む。
 * - 限界: 別の画面のリンクが、自分で書いた URL とたまたま同じなら取り込まない（読み直しもしない）。
 *
 * 対象の詳細画面（Issue #553）との往復も `isReturnFromEntity()` で見分ける。
 */
export function createQuietHashWriter() {
  let lastWritten: string | null = null
  // この画面から対象の詳細画面へ移ったときの、この画面のハッシュ
  let leftForEntity: string | null = null
  return {
    write(hash: string): void {
      if (window.location.hash !== hash) {
        const { pathname, search } = window.location
        window.history.replaceState(window.history.state, '', `${pathname}${search}${hash}`)
      }
      // 書いたあとの実際の値で覚える（ブラウザが文字を符号化し直しても比べられるように）
      lastWritten = window.location.hash
    },
    /** 今の URL のハッシュが、最後に自分で書いたものと同じなら true。 */
    isOwnHash(): boolean {
      return lastWritten !== null && window.location.hash === lastWritten
    },
    /** ほかの URL を取り込んだときに呼ぶ。 */
    forget(): void {
      lastWritten = null
    },
    /**
     * hashchange ごとに呼び、対象の詳細画面から、入る前のこの画面の URL へ戻ったとき（画面の「戻る」・ブラウザの戻る）に
     * true を返す。このとき画面はまだその URL の条件（＋あとから入れた絞り込みとページ）なので、取り込み直さない。
     * 詳細画面の中で対象を移ってから戻っても同じ。詳細画面のリンクで別の条件の URL に来たとき、ほかのタブを経て
     * 同じ URL のリンクで来たときは false（取り込む）。
     * 横断検索で選んだ URL（`markExplicitNavigation()`）は、入る前と同じでも取り込む。
     * 限界: 詳細画面のリンクが、入る前の URL とたまたま同じなら、戻ったものとして取り込まない。
     */
    isReturnFromEntity(event: HashChangeEvent, ownTab: string): boolean {
      // 印は、印を付けた URL への移動にだけ効かせ、ほかの URL へ移ったら消す。同じ hashchange を受けるほかの画面
      // （イベントとログ）が先に読んでも、どの画面にも同じ答えになるよう、ここでは印を付けた URL への移動では消さない
      if (explicitHash !== null && hashOfUrl(event.newURL) !== explicitHash) explicitHash = null
      const explicit = explicitHash !== null && window.location.hash === explicitHash
      const previous = hashOfUrl(event.oldURL)
      const previousTab = previous === null ? null : parseAppHash(previous).tab
      const currentTab = parseAppHash(window.location.hash).tab
      if (currentTab === 'entity') {
        if (previousTab === ownTab) leftForEntity = previous
        return false
      }
      if (currentTab !== ownTab) return false
      const left = leftForEntity
      leftForEntity = null
      return !explicit && previousTab === 'entity' && left !== null && window.location.hash === left
    },
  }
}
