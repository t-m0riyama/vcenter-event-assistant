/** チャットのタブに渡す「この期間・この vCenter で質問したい」という条件。対象（entity）などの絞り込みは渡せない。 */
export type ChatHandoff = {
  /** 期間（UTC の ISO 8601）。秒・ミリ秒まで、そのままチャットの送信に使う。 */
  from: string
  to: string
  /** null は vCenter の指定なし（すべて）。 */
  vcenterId: string | null
  /** タイムラインで絞っていて、チャットには引き継がれないもの（「対象」「起点」など）。注記に出す。 */
  narrowedBy: string[]
  /** 保存済みのスナップショットの表示中に渡したか。チャットは現在のデータを集計するので、注記で伝える。 */
  fromSavedSnapshot: boolean
  /**
   * 引き継ぎ元。省略はタイムラインの「この範囲をチャットで分析」。`explain` は出来事からの
   * 「この出来事を説明させる」（Issue #557）で、注記の文を変える。
   */
  origin?: 'timeline' | 'explain'
  /** 質問の下書き。今の下書きの末尾に足す（同じ質問がすでにあれば足さない。送信はしない）。 */
  draft?: string
  /** 説明させる出来事が範囲（まとめた行・障害パターン）か。注記の期間の言い方を変える。 */
  explainSpanned?: boolean
  /** 下書きに入れた対象の名前。匿名化が有効なとき、チャットの要求で対象として登録させる。 */
  entityName?: string
  /** `entityName` があるときの、対象の行を省いた下書き。匿名化の登録の上限で名前を足せないときに使う。 */
  draftWithoutEntity?: string
}

/** チャットのタブで一度だけ適用する条件。`nonce` が変わるたびに適用する（適用したら呼び出し側が消す）。 */
export type ChatHandoffInput = { focus: ChatHandoff; nonce: number }
