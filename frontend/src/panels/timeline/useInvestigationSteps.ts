import { useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState } from 'react'

import {
  startStepOf,
  STEP_OF_DONE_KEY,
  type InvestigationDoneKey,
  type InvestigationStep,
  type TimelineEntry,
} from './investigationSteps'

export type InvestigationStepsState = {
  /** 今いる段。 */
  readonly step: InvestigationStep
  /** これまでに進んだ最も先の段。 */
  readonly furthest: InvestigationStep
  /** 済んだ操作の集合。 */
  readonly done: ReadonlySet<InvestigationDoneKey>
  /**
   * 今の世代（最後に条件を確定したあと、保存結果から外れたあと、入口から作り直したあと）に済ませた操作。
   * 調査の跡に数えるのはこちらだけにする（利用者の決定 A。前の世代の済みで、跡がずっと真にならないように）。
   */
  readonly recentDone: ReadonlySet<InvestigationDoneKey>
  /** 要確認の段（2・3・4 のどれか）。条件を確定したときと、保存結果から外れたときに、調査の跡があれば付ける（6.3・4.3）。 */
  readonly stale: ReadonlySet<InvestigationStep>
  /** 要確認を付けた理由。見出しの 4 行目の文を選ぶのに使う。 */
  readonly staleReason: InvestigationStaleReason | null
  /** 最後に開いた・強調で移った行の ID。 */
  readonly lastRowId: string | null
  /** 作り直したときの入口の回数。コントローラの `entryNonce` と比べる。 */
  readonly entryNonce: number
  /** 最後に見た `requestedConditionsKey`。 */
  readonly conditionsKey: string | null
  /** 入口から作り直したあと、最初の結果をまだ受け取っていない（失敗なら段 1 から始め直す）。 */
  readonly awaitingStart: boolean
  /** 利用者が別の段へ移った回数（入口から作り直すと 0 に戻る）。読み上げの時期を決めるのに使う。 */
  readonly moves: number
  /**
   * 調査の対象が替わるたびに替わる世代（入口から作り直したとき、条件を変えたとき、要確認を付けたとき）。
   * 書き出しや保存のように終わってから済みにする操作は、始めたときの世代を渡し、世代が替わっていたら済みにしない。
   */
  readonly epoch: number
}

/** `conditions` は条件を確定して読み直した（6.3）、`saved` は保存結果から現在のデータに替えた（4.3）。 */
export type InvestigationStaleReason = 'conditions' | 'saved'

type Action =
  | { type: 'reset'; entry: TimelineEntry; entryNonce: number; conditionsKey: string | null }
  | { type: 'conditionsChanged'; conditionsKey: string | null }
  | { type: 'settle'; blocked: boolean }
  | { type: 'go'; step: InvestigationStep }
  | { type: 'done'; key: InvestigationDoneKey; epoch?: number }
  /** 条件を確定した・保存結果から外れた。跡があれば要確認を付け（`steps` が空なら付けない）、今の世代を始め直す。 */
  | { type: 'commit'; reason: InvestigationStaleReason; steps: ReadonlySet<InvestigationStep> }
  | { type: 'lastRow'; id: string }

const EMPTY = new Set<never>()

function initialState(entry: TimelineEntry, entryNonce: number, conditionsKey: string | null, epoch = 0): InvestigationStepsState {
  const step = startStepOf(entry)
  return {
    step,
    furthest: step,
    done: EMPTY,
    recentDone: EMPTY,
    stale: EMPTY,
    staleReason: null,
    lastRowId: null,
    entryNonce,
    conditionsKey,
    awaitingStart: true,
    moves: 0,
    epoch,
  }
}

export function investigationStepsReducer(state: InvestigationStepsState, action: Action): InvestigationStepsState {
  switch (action.type) {
    case 'reset':
      return initialState(action.entry, action.entryNonce, action.conditionsKey, state.epoch + 1)
    case 'conditionsChanged':
      // 済んだ操作は空にしない（調査の跡を保つ）。条件を確定したときの要確認は 'commit' で付ける（6.3）。
      // 保存結果から外れたとき（保存結果の表示中は鍵が無い）は世代も保つ（4.3）。
      if (state.conditionsKey === null) return { ...state, conditionsKey: action.conditionsKey }
      // 前の結果で始めた書き出しや保存が、新しい結果の段 4 を済みにしないよう、世代は替える。
      return { ...state, conditionsKey: action.conditionsKey, epoch: state.epoch + 1 }
    case 'commit': {
      // 確定してから読み込みの鍵が替わるまでの間に、前の結果で始めた書き出しが終わっても、段 4 の要確認を外さない。
      // 跡が無ければ要確認は付けず、世代も替えない（条件を変えたときの世代は 'conditionsChanged' で替わる）。
      if (action.steps.size === 0) return state.recentDone.size === 0 ? state : { ...state, recentDone: EMPTY }
      const stale = new Set([...state.stale, ...action.steps])
      return { ...state, recentDone: EMPTY, stale, staleReason: action.reason, epoch: state.epoch + 1 }
    }
    case 'settle':
      if (!state.awaitingStart) return state
      return action.blocked
        ? { ...state, awaitingStart: false, step: 1, furthest: 1 }
        : { ...state, awaitingStart: false }
    case 'go':
      return {
        ...state,
        step: action.step,
        furthest: Math.max(state.furthest, action.step) as InvestigationStep,
        awaitingStart: false,
        moves: action.step === state.step ? state.moves : state.moves + 1,
      }
    case 'done': {
      // 始めたあとに済んだ操作が空になっていたら（別の調査になっていたら）、済みにしない。
      if (action.epoch !== undefined && action.epoch !== state.epoch) return state
      const step = STEP_OF_DONE_KEY[action.key]
      const stale = state.stale.has(step) ? new Set([...state.stale].filter((s) => s !== step)) : state.stale
      if (state.done.has(action.key) && state.recentDone.has(action.key) && stale === state.stale) return state
      return {
        ...state,
        done: state.done.has(action.key) ? state.done : new Set([...state.done, action.key]),
        recentDone: state.recentDone.has(action.key) ? state.recentDone : new Set([...state.recentDone, action.key]),
        stale,
        staleReason: stale.size > 0 ? state.staleReason : null,
      }
    }
    case 'lastRow':
      return state.lastRowId === action.id ? state : { ...state, lastRowId: action.id }
  }
}

/**
 * 調査の 4 段の状態。入口（`entry`・`entryNonce`）はコントローラが決め、ここでは受け取るだけにする。
 *
 * - `entryNonce` が変わったら、段の状態を入口から作り直す。
 * - `requestedConditionsKey` が変わっても、済んだ操作は空にしない（世代だけ替える）。
 *   要確認は、条件を確定したときと保存結果から外れたときに、呼び出し側が `markCommitted` で付ける（6.3・4.3）。
 * - 作り直したあと最初に受け取った結果が失敗・0 件・未確定なら、利用者がまだ段を移っていなければ段 1 にする。
 *
 * どれも描画の途中で前回の値と比べて更新する（effect にすると 1 フレームだけ古い段で描かれる）。
 */
export function useInvestigationSteps({
  entry,
  entryNonce,
  requestedConditionsKey,
  resultSettled,
  resultBlocked,
}: {
  entry: TimelineEntry
  entryNonce: number
  requestedConditionsKey: string | null
  /** 今の条件に対する結果（成功・失敗・URL の問題）が出たか。 */
  resultSettled: boolean
  resultBlocked: boolean
}) {
  const [state, dispatch] = useReducer(
    investigationStepsReducer,
    undefined,
    () => initialState(entry, entryNonce, requestedConditionsKey),
  )
  if (state.entryNonce !== entryNonce) {
    dispatch({ type: 'reset', entry, entryNonce, conditionsKey: requestedConditionsKey })
  } else if (state.conditionsKey !== requestedConditionsKey) {
    dispatch({ type: 'conditionsChanged', conditionsKey: requestedConditionsKey })
  } else if (state.awaitingStart && resultSettled) {
    dispatch({ type: 'settle', blocked: resultBlocked })
  }

  const go = useCallback((step: InvestigationStep) => dispatch({ type: 'go', step }), [])
  const markDone = useCallback((key: InvestigationDoneKey, options: { epoch?: number } = {}) => {
    dispatch({ type: 'done', key, epoch: options.epoch })
  }, [])
  /**
   * 条件を確定した・保存結果から外れたことを伝える。`steps` の段を要確認にし（空なら付けない）、今の世代を始め直す。
   * 付ける段は呼び出し側が {@link staleStepsOnCommit} で決める。
   */
  const markCommitted = useCallback(
    (reason: InvestigationStaleReason, steps: ReadonlySet<InvestigationStep>) => dispatch({ type: 'commit', reason, steps }),
    [],
  )
  const setLastRow = useCallback((id: string) => dispatch({ type: 'lastRow', id }), [])
  return { state, go, markDone, markCommitted, setLastRow }
}

/** 結果の知らせが替わってから、次にすることを読み上げるまでの間（読み込みの状態や alert の読み上げと重ねない）。 */
export const NEXT_ACTION_ANNOUNCE_DELAY_MS = 1500

/**
 * 次にすることの読み上げる文。見える文は行を開くたびなどにも替わるが、読み上げるのは次のときだけにする。
 *
 * - 結果の知らせ（`quietKey`: 読み込みの状態の文・エラー・入口など）が替わり、読み込み中でなくなってから
 *   {@link NEXT_ACTION_ANNOUNCE_DELAY_MS} たったとき。結果に合わせて段が替わったとき（失敗・0 件で段 1、
 *   起点付きで段 3 から始めるなど）もこちらで読み上げ、`role="status"` や `alert` と同時に鳴らさない。
 * - 利用者が段を移ったとき（`moves` が増えたとき）。ただし結果の知らせが落ち着くまでの間は、上の読み上げに任せる。
 */
export function useNextActionAnnouncement(text: string, { moves, loading, quietKey }: {
  moves: number
  loading: boolean
  quietKey: string
}) {
  const [announced, setAnnounced] = useState('')
  const latestText = useRef(text)
  useLayoutEffect(() => {
    latestText.current = text
  })
  const settling = useRef(true)
  // 段の移動の effect より先に置き、同じ描画で結果の知らせも替わったときは落ち着くまで待つ。
  useEffect(() => {
    settling.current = true
    if (loading) return
    const timer = window.setTimeout(() => {
      settling.current = false
      setAnnounced(latestText.current)
    }, NEXT_ACTION_ANNOUNCE_DELAY_MS)
    return () => window.clearTimeout(timer)
  }, [loading, quietKey])
  const previousMoves = useRef(moves)
  useEffect(() => {
    const moved = moves > previousMoves.current
    previousMoves.current = moves
    if (!moved || settling.current) return
    setAnnounced(latestText.current)
  }, [moves])
  return announced
}
