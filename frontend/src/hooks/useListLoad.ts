import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { toErrorMessage } from '../utils/errors'

/**
 * 一覧の状態。``loading`` は条件を変えた読み込み中（自動更新・再試行は含めない）、``error`` は直近の取得の失敗、
 * ``invalid`` は入力（期間など）が誤っていて取得していない。
 * 最初の表示は読み込み中から始め、取得前に「全 0 件」を出さない。
 */
export type ListStatus = 'loading' | 'ready' | 'error' | 'invalid'

export type ListLoadOptions = {
  /**
   * 自動更新・再試行。直前に試したのと同じ条件なら、読み込み中を出さずに今の表示（一覧・失敗の欄）を残したまま取り直す。
   * ``onStart``（上の帯の知らせを消すなど）も呼ばない。
   */
  background?: boolean
  /**
   * 同じ条件の進行中の取得に合流せず、新しく取り直す。解消・削除などの変更の後の取り直しに使う
   * （変更の前に始まった自動更新の応答は、変更の前の一覧を持つため）。``background`` と一緒に使うと表示を残したまま取り直す。
   *
   * ``load`` は描画の後の条件を読む。同じハンドラの中で ``setPage`` などを呼んだ直後に ``load`` を呼ぶと、前の条件で取る。
   */
  force?: boolean
}

/**
 * 今の取得条件。
 * - ``key`` は条件を表す文字列（クエリ文字列など）。同じ ``key`` なら同じ一覧とみなす。``key`` が変わると取り直す。
 * - ``{ invalid: true, message }`` は入力の誤りで取得しない。``message`` が変わると ``onInvalid`` を呼び直す。
 * - ``null`` は取得しない（一覧を表示していない間など）。状態はそのまま残し、進行中の取得は無効にする
 *   （表示していない間に届いた応答で、ページの補正などを起こさない）。
 */
export type ListQuery<T> =
  | { key: string; fetch: (signal: AbortSignal) => Promise<T> }
  | { invalid: true; message?: string }
  | null

export type ListLoadCallbacks<T> = {
  /**
   * 取得できたデータを表示に反映する。件数が減ってページを補正したときは反映せずに true を返す（補正後の取得を待つ）。
   * true は ``key`` が必ず変わるとき（ページを変えたとき）だけ返す。変わらないと読み込み中のまま止まる。
   */
  onData: (data: T) => boolean | void
  /** 表示中の一覧を消す（別の条件の取得が失敗したときと、入力が誤っているとき） */
  onClear: () => void
  /** 読み込み中を出す取得を始めたとき（上の帯の知らせを消すなど） */
  onStart?: () => void
  /** 入力の誤りで取得しないとき（理由を上の帯に出すなど） */
  onInvalid?: (message: string | undefined) => void
}

export type ListLoad = ReturnType<typeof useListLoad>

const INVALID_KEY = '\u0000invalid'

/**
 * 一覧の取得の状態（読み込み中・失敗・再試行）と、非同期の取得の合流をまとめる（Issue #500・#501 の規則）。
 *
 * - 遅れて届いた古い応答は要求の連番で捨て、新しい条件の一覧を上書きしない。
 * - 失敗したとき、同じ条件で取得した一覧だけを残す（取得時刻 ``fetchedAt`` を示せるように）。別の条件の一覧は消す。
 * - 自動更新・再試行（``background``）は、同じ条件の取得が進行中なら新しい要求を出さずにその結果を待つ。
 *   間隔より遅い応答でも、更新のたびに捨て続けて読み込み中のまま止まらないようにするため。
 * - 「再試行中…」は要求の連番に結びつけ、条件が変わって古い取得が無効になったら解く。
 *   ページの補正で取り直すときは、補正したページの取得へ再試行を引き継ぐ。
 *
 * ``query`` と ``callbacks`` は毎回の描画の値を渡してよい（最新の値を読む）。取得は ``query`` の ``key`` が変わったときに始める。
 * ページ・件数・データそのものは呼び出し側が持つ。
 */
export function useListLoad<T>(query: ListQuery<T>, callbacks: ListLoadCallbacks<T>) {
  const queryRef = useRef(query)
  const callbacksRef = useRef(callbacks)
  useLayoutEffect(() => {
    queryRef.current = query
    callbacksRef.current = callbacks
  })

  const [status, setStatusState] = useState<ListStatus>('loading')
  /** 描画を待たずに今の状態を読む（タブを開き直したときの判定に使う）。 */
  const statusRef = useRef<ListStatus>('loading')
  const setStatus = useCallback((next: ListStatus) => {
    statusRef.current = next
    setStatusState(next)
  }, [])
  const [retrying, setRetrying] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  /** 表示中の一覧を取得した時刻（ISO）。失敗したときに、残した一覧がいつのものかを示す。 */
  const [fetchedAt, setFetchedAt] = useState<string | null>(null)
  /** 表示中の一覧の取得条件。失敗したとき、同じ条件の一覧だけを残すのに使う。 */
  const rowsKeyRef = useRef<string | null>(null)
  /** 直前に試した取得条件（失敗を含む）。失敗中の自動更新・再試行を、表示を残したままの取り直しにするのに使う。 */
  const attemptedKeyRef = useRef<string | null>(null)
  /** 要求の連番。遅れて届いた古い応答で状態を上書きしない。 */
  const requestSeqRef = useRef(0)
  /** 進行中の取得。自動更新・再試行が同じ条件の取得を追い越して、応答を捨て続けないようにする。 */
  const inFlightRef = useRef<{ seq: number; key: string; promise: Promise<void> } | null>(null)
  /** 最新の要求の取り消し。新しい要求を出したときと、アンマウントしたときに古い要求を取り消す。 */
  const abortRef = useRef<AbortController | null>(null)
  /** 古い取得を無効にする（応答は捨て、要求は取り消す）。 */
  const invalidate = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    return ++requestSeqRef.current
  }, [])
  /** 「再試行」で始めた（または待っている）取得の連番。条件が変わってその取得が無効になったら「再試行中…」を解く。 */
  const retrySeqRef = useRef<number | null>(null)
  const retryRequestedRef = useRef(false)
  /** 再試行の応答でページを補正した。補正したページの取得へ再試行を引き継ぐ。 */
  const retryCarryRef = useRef(false)
  const endRetry = useCallback(() => {
    retrySeqRef.current = null
    retryCarryRef.current = false
    setRetrying(false)
  }, [])
  /** 新しい取得を始めた（古い取得が無効になった）ときに呼ぶ。再試行で始めたものなら連番を覚える。 */
  const trackRetry = useCallback((seq: number) => {
    if (retryRequestedRef.current || retryCarryRef.current) {
      retryRequestedRef.current = false
      retryCarryRef.current = false
      retrySeqRef.current = seq
    } else if (retrySeqRef.current !== null) {
      endRetry()
    }
  }, [endRetry])

  const load = useCallback(async (options: ListLoadOptions = {}): Promise<void> => {
    const current = queryRef.current
    // 取得を始めるときの値を使う（応答が届くまでに描画が進んでも、その取得の条件のまま反映する）
    const cb = callbacksRef.current
    if (current === null) return
    if ('invalid' in current) {
      // 取得中の応答は捨てる
      invalidate()
      retryRequestedRef.current = false
      endRetry()
      // 取得していないので、前の条件の一覧や失敗の欄は残さず、件数も 0 と出さない
      cb.onInvalid?.(current.message)
      rowsKeyRef.current = null
      attemptedKeyRef.current = null
      cb.onClear()
      setFetchedAt(null)
      setListError(null)
      setStatus('invalid')
      return
    }
    const { key, fetch } = current
    const inFlight = inFlightRef.current
    if (options.background === true && options.force !== true && inFlight && inFlight.seq === requestSeqRef.current && inFlight.key === key) {
      // 同じ条件の取得が進行中。新しい要求は出さず、その結果を待つ（間隔より遅い応答でも、いつか表示に反映される）
      if (retryRequestedRef.current) {
        retryRequestedRef.current = false
        retrySeqRef.current = inFlight.seq
      }
      return inFlight.promise
    }
    const seq = invalidate()
    const controller = new AbortController()
    abortRef.current = controller
    trackRetry(seq)
    const isCurrent = () => seq === requestSeqRef.current
    const background =
      options.background === true &&
      (rowsKeyRef.current === key || (statusRef.current === 'error' && attemptedKeyRef.current === key))
    attemptedKeyRef.current = key
    if (!background) {
      cb.onStart?.()
      setStatus('loading')
    }
    const promise = fetchAndApply()
    inFlightRef.current = { seq, key, promise }
    try {
      await promise
    } finally {
      if (inFlightRef.current?.seq === seq) inFlightRef.current = null
      if (retrySeqRef.current === seq) endRetry()
      if (abortRef.current === controller) abortRef.current = null
    }

    async function fetchAndApply(): Promise<void> {
      try {
        const data = await fetch(controller.signal)
        if (!isCurrent()) return
        if (cb.onData(data) === true) {
          // 件数が減ってページが範囲の外になった。補正したページの読み込みを待つ（空の一覧を出さない）
          setStatus('loading')
          if (retrySeqRef.current === seq) {
            retrySeqRef.current = null
            retryCarryRef.current = true
          }
          return
        }
        rowsKeyRef.current = key
        setFetchedAt(new Date().toISOString())
        setListError(null)
        setStatus('ready')
      } catch (e) {
        if (!isCurrent()) return
        // 失敗は一覧の位置に出す（上の帯には重ねない）。別の条件の一覧は残さない
        if (rowsKeyRef.current !== key) {
          rowsKeyRef.current = null
          cb.onClear()
          setFetchedAt(null)
        }
        setListError(toErrorMessage(e))
        setStatus('error')
      }
    }
  }, [setStatus, trackRetry, endRetry, invalidate])

  // アンマウントしたら要求を取り消し、届いた応答も捨てる
  useEffect(() => () => {
    invalidate()
  }, [invalidate])

  const queryKey = query === null ? null : 'invalid' in query ? `${INVALID_KEY}${query.message ?? ''}` : query.key
  useEffect(() => {
    if (queryKey === null) {
      // 表示していない間に届いた応答で、一覧やページを書き換えない（戻ったときは key が変わるので取り直す）
      // 「再試行中…」は、無効にした取得の後始末か、戻ったときの次の取得で解く
      invalidate()
      return
    }
    void load()
  }, [queryKey, load, invalidate])

  /** 失敗の欄の「再試行」。欄（とボタン）を残したまま取り直し、フォーカスを失わせない。 */
  const retry = useCallback(async () => {
    setRetrying(true)
    retryRequestedRef.current = true
    await load({ background: true })
    // 入力の誤りなどで取得を始めなかったとき
    if (retryRequestedRef.current) {
      retryRequestedRef.current = false
      endRetry()
    }
  }, [load, endRetry])

  /** タブを開き直したとき、失敗したままなら取り直す。描画を待たずに状態を見るので、条件の変更と重なっても二重に取らない。 */
  const reloadIfFailed = useCallback(() => {
    if (statusRef.current === 'error') void load({ background: true })
  }, [load])

  return { status, listError, fetchedAt, retrying, load, retry, reloadIfFailed }
}
