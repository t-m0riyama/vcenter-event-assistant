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
  /** 要確認の段（2・3・4 のどれか）。要確認を付ける処理は G2 で足す。 */
  readonly stale: ReadonlySet<InvestigationStep>
  /** 最後に開いた・強調で移った行の ID。 */
  readonly lastRowId: string | null
  /** 作り直したときの入口の回数。コントローラの `entryNonce` と比べる。 */
  readonly entryNonce: number
  /** 最後に見た `requestedConditionsKey`。 */
  readonly conditionsKey: string | null
  /** 入口から作り直したあと、最初の結果をまだ受け取っていない（失敗なら段 1 から始め直す）。 */
  readonly awaitingStart: boolean
  /** 次に条件が変わっても残す鍵（拡大のように、操作そのものが条件を変えるもの）。 */
  readonly keepOnConditionsChange: ReadonlySet<InvestigationDoneKey>
  /** 利用者が別の段へ移った回数（入口から作り直すと 0 に戻る）。読み上げの時期を決めるのに使う。 */
  readonly moves: number
  /**
   * 済んだ操作を空にするたびに替わる世代（入口から作り直したときと、条件を変えたとき）。
   * 書き出しや保存のように終わってから済みにする操作は、始めたときの世代を渡し、世代が替わっていたら済みにしない。
   */
  readonly epoch: number
}

type Action =
  | { type: 'reset'; entry: TimelineEntry; entryNonce: number; conditionsKey: string | null }
  | { type: 'conditionsChanged'; conditionsKey: string | null }
  | { type: 'settle'; blocked: boolean }
  | { type: 'go'; step: InvestigationStep }
  | { type: 'done'; key: InvestigationDoneKey; keepOnConditionsChange: boolean; epoch?: number }
  | { type: 'lastRow'; id: string }

const EMPTY = new Set<never>()

function initialState(entry: TimelineEntry, entryNonce: number, conditionsKey: string | null, epoch = 0): InvestigationStepsState {
  const step = startStepOf(entry)
  return {
    step,
    furthest: step,
    done: EMPTY,
    stale: EMPTY,
    lastRowId: null,
    entryNonce,
    conditionsKey,
    awaitingStart: true,
    keepOnConditionsChange: EMPTY,
    moves: 0,
    epoch,
  }
}

export function investigationStepsReducer(state: InvestigationStepsState, action: Action): InvestigationStepsState {
  switch (action.type) {
    case 'reset':
      return initialState(action.entry, action.entryNonce, action.conditionsKey, state.epoch + 1)
    case 'conditionsChanged': {
      // 保存結果から外れたとき（保存結果の表示中は鍵が無い）は、調査の跡を保つ（4.3。要確認にするのは G2）。
      if (state.conditionsKey === null) {
        return { ...state, conditionsKey: action.conditionsKey, keepOnConditionsChange: EMPTY }
      }
      // F1b から G2 までの間の扱い: 条件を変えた読み込みでは、段 2〜4 の済んだ操作を空にする。
      // 新しい結果の上に「（済み）」を残さないため。確かめていた行は残す。
      const done = new Set([...state.done].filter((key) =>
        STEP_OF_DONE_KEY[key] === 1 || state.keepOnConditionsChange.has(key)))
      return { ...state, conditionsKey: action.conditionsKey, done, keepOnConditionsChange: EMPTY, epoch: state.epoch + 1 }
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
      const keep = action.keepOnConditionsChange
        ? new Set([...state.keepOnConditionsChange, action.key])
        : state.keepOnConditionsChange
      if (state.done.has(action.key) && stale === state.stale && keep === state.keepOnConditionsChange) return state
      return { ...state, done: new Set([...state.done, action.key]), stale, keepOnConditionsChange: keep }
    }
    case 'lastRow':
      return state.lastRowId === action.id ? state : { ...state, lastRowId: action.id }
  }
}

/**
 * 調査の 4 段の状態。入口（`entry`・`entryNonce`）はコントローラが決め、ここでは受け取るだけにする。
 *
 * - `entryNonce` が変わったら、段の状態を入口から作り直す。
 * - `requestedConditionsKey` が変わったら、段 2〜4 の済んだ操作を空にする（G2 で要確認に置き換える）。
 *   鍵が無い状態（保存結果の表示中）から替わったときは、保存結果から外れただけなので保つ（4.3）。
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
  const markDone = useCallback((key: InvestigationDoneKey, options: { keepOnConditionsChange?: boolean; epoch?: number } = {}) => {
    dispatch({ type: 'done', key, keepOnConditionsChange: options.keepOnConditionsChange ?? false, epoch: options.epoch })
  }, [])
  const setLastRow = useCallback((id: string) => dispatch({ type: 'lastRow', id }), [])
  return { state, go, markDone, setLastRow }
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
