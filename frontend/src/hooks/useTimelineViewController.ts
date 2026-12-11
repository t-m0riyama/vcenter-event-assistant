import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { ApiError, apiGet } from '../api'
import {
  postIncidentTimelineView,
  TimelineBusyError,
  TimelineRateLimitedError,
  TimelineRequestSupersededError,
} from '../api/incidentTimelineView'
import type { InventoryConfigDiffQuery } from '../api/inventory'
import type {
  IncidentTimelineViewRequest,
  IncidentTimelineViewResponse,
  SavedIncidentTimelineViewRequest,
  VCenter,
} from '../api/schemas'
import { validateApiRange } from '../datetime/apiRangeLimit'
import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import { resolveEditedRange } from '../datetime/resolveEditedRange'
import { useTimeZone } from '../datetime/useTimeZone'
import {
  zonedRangePartsFromUtcIsoEndpoints,
  type ZonedRangeParts,
} from '../datetime/zonedRangeParts'
import {
  buildViewRequest,
  conditionsFromViewRequest,
  resolveTimelineRange,
  widenRange,
  widenRangeBackward,
  type ResolvedRange,
  type TimelineSortOrder,
} from '../panels/timeline/timelineModel'
import type { TimelineEntry } from '../panels/timeline/investigationSteps'
import { describeBackgroundUpdate, type BackgroundUpdate } from '../panels/timeline/autoRefresh'
import {
  applyConditionDraft,
  EMPTY_CONDITION_DRAFT,
  isEmptyConditionDraft,
  normalizeConditionDraft,
  type ConditionDraft,
  type DraftRange,
} from '../panels/timeline/describeConditionChanges'
import { parseAppHash } from '../routing/appHashRouting'
import {
  buildTimelineHash,
  DEFAULT_TIMELINE_CONDITIONS,
  readTimelineHash,
  replaceTimelineHash,
  type TimelineSymptomId,
  TIMELINE_ROLLING_PRESETS,
  TIMELINE_SOURCE_KINDS,
  type TimelineConditions,
  type TimelineRange,
  type TimelineSourceKind,
} from '../routing/timelineHash'
import { asArray } from '../utils/asArray'
import { toErrorMessage } from '../utils/errors'

/** 並び順の保存先（旧タイムラインから引き継ぐ）。 */
export const TIMELINE_SORT_ORDER_STORAGE_KEY = 'vea.timeline.sort_order'
/** 対象の検索欄の入力が止まってから下書きに書くまでの待ち時間（ミリ秒）。 */
export const TIMELINE_ENTITY_DEBOUNCE_MS = 400
const SNAPSHOT_REAGGREGATED_NOTICE = 'このスナップショットには保存結果がないため、保存した条件で現在のデータを集計します。'
/** URL の取り込みやスナップショットで開き直し、下書きを捨てたときの知らせ（6.4）。 */
export const DRAFT_DISCARDED_NOTICE = '新しい条件で開いたため、読み込んでいなかった変更を捨てました。'
/** 下書きを通さずにすぐ読み直した操作の知らせ（13 章の決定 2）。要確認は付けない。 */
export const IMMEDIATE_CHANGE_NOTICES = {
  zoom: '拡大したため、手掛かりと一覧は新しい期間の結果です。',
  undoZoom: '絞り込み前の期間に戻したため、手掛かりと一覧はその期間の結果です。',
  anchor: '起点を付けて読み直したため、手掛かりと一覧は新しい起点の結果です。',
  clearAnchor: '起点を解除して読み直したため、手掛かりと一覧は起点なしの結果です。',
} as const
/** 状態の行に 1 行で出す短い形（利用者の決定 B）。上の文は「詳しく」に入れる。 */
export const IMMEDIATE_CHANGE_SHORT_NOTICES: Record<ImmediateChangeKind, string> = {
  zoom: '拡大した期間で読み直しました。',
  undoZoom: '拡大前の期間に戻しました。',
  anchor: '起点を付けて読み直しました。',
  clearAnchor: '起点を外して読み直しました。',
}
export type ImmediateChangeKind = keyof typeof IMMEDIATE_CHANGE_NOTICES
/** すぐ読み直した操作の知らせ。`seq` は出した順の番号（{@link useTimelineViewController} の `getChangeNoticeSeq`）。 */
export type ImmediateChangeNotice = {
  readonly kind: ImmediateChangeKind
  readonly text: string
  readonly short: string
  readonly seq: number
  /** 保存結果の表示中の操作（拡大・戻す・起点）で、保存結果から外れたか。このときは要確認の文を優先する（パネルが決める）。 */
  readonly leftSaved: boolean
}

/** `invalid` は期間・URL などの入力の誤り、`busy` は混み合い（503）、`rate_limited` は 429、`error` はそれ以外。 */
export type TimelineLoadError = {
  readonly kind: 'invalid' | 'busy' | 'rate_limited' | 'error'
  readonly message: string
}

type Job = {
  readonly id: number
  readonly loadKey: string
  readonly conditionsKey: string
  readonly body: ReturnType<typeof buildViewRequest> | null
  readonly period: ResolvedPeriod
  /** 再試行の待ちを中断するための印。次の要求を予約すると中断する。 */
  readonly abort: AbortController
  /**
   * 自動更新の裏の読み直し（Issue #547）。読み込み中・失敗の表示を出さず、表示中の結果を消さない。
   * 応答が届いたときに `hold()` が真（調査の途中）なら、結果を入れ替えずに新しい出来事を数えるだけにする。
   */
  readonly background?: {
    readonly hold: () => boolean
    readonly configDiffQuery: InventoryConfigDiffQuery | null
  }
}

type ResolvedPeriod = {
  readonly selection: TimelineRange
  readonly endpoints: ResolvedRange
  readonly resolvedAtMs: number
}

/** 保存済みスナップショットの結果を表示しているときの内容。条件を変えるか再集計すると外れる。 */
export type SavedViewState = {
  readonly snapshotId: string
  readonly note: string
  /** 保存した日時（UTC の ISO 8601）。 */
  readonly savedAt: string
  readonly result: IncidentTimelineViewResponse
  readonly range: ResolvedRange
}

/** 保存済みの結果を読めず、現在のデータで再集計したときの注記。 */
export const SAVED_RESULT_UNREADABLE_NOTICE =
  '保存時点の結果はいまの形式で読めないため、現在のデータで再集計しました。'

function readSortOrder(): TimelineSortOrder {
  try {
    return localStorage.getItem(TIMELINE_SORT_ORDER_STORAGE_KEY) === 'asc' ? 'asc' : 'desc'
  } catch {
    return 'desc'
  }
}

function toLoadError(e: unknown): TimelineLoadError {
  if (e instanceof TimelineBusyError) return { kind: 'busy', message: e.message }
  if (e instanceof TimelineRateLimitedError) return { kind: 'rate_limited', message: e.message }
  // 422（件数が多すぎるなど）は同じ条件で読み直しても同じ結果なので、入力の誤りと同じ扱い（読み直しは出さない）。
  // サーバの detail は ApiError が message にしている
  if (e instanceof ApiError && e.status === 422) return { kind: 'invalid', message: e.message }
  return { kind: 'error', message: toErrorMessage(e) }
}

/**
 * URL の条件から入口を決める（4.1 の 2〜4）。起点と対象の両方があるときは起点付き（13 章の決定 4）。
 * 対象を絞る入口は、vCenter と moid の両方があるときだけ（moid は vCenter が分かるときだけ使うため）。
 */
export function entryFromConditions(conditions: TimelineConditions): TimelineEntry {
  if (conditions.anchor !== null) return 'anchor'
  return conditions.vcenterId && conditions.entityMoid ? 'target' : 'direct'
}

/** 保存結果から外れたときの入口（4.3）。起点があれば起点付き、なければ直接開く。 */
function entryAfterSaved(conditions: TimelineConditions): TimelineEntry {
  return conditions.anchor !== null ? 'anchor' : 'direct'
}

function configDiffQueryFor(conditions: TimelineConditions, range: ResolvedRange): InventoryConfigDiffQuery | null {
  const { vcenterId, entityMoid } = conditions
  return vcenterId && entityMoid ? { ...range, vcenter_id: vcenterId, entity_moid: entityMoid } : null
}

/**
 * タイムラインタブの条件・URL・読み込みをまとめる。
 *
 * - 条件の正本は UTC の {@link TimelineConditions}。URL のハッシュと一致させる（履歴は replace）。
 * - タブが表示中（`active`）のときだけ URL を書く。パネルは非表示でもマウントされたままで、
 *   別のタブの URL を奪わないため。
 * - 条件の欄の変更は下書き（`draft`）に書き、`commitDraft()` で確定するまで読み込まない（6.1）。
 *   拡大・起点・期間を広げる・対象で絞るは、下書きを通さずに確定した条件を変える（6.4）。
 * - 確定した条件が変わると自動で読み込む。サーバは利用者ごとの同時実行数が 1 で、重ねると 503 になるので、
 *   送信中は 1 本だけにし、その間に条件が変わったら最新の条件を 1 つだけ保留して、終わってから送る。
 *   古い要求の応答は捨てる。
 */
/**
 * 読み込んでいない変更があるか（6.1）。下書きの差分のほか、対象の欄の待ち時間の途中の入力と、期間の入力欄で入力したが
 * 「この期間にする」を押していない値（誤った値を含む）も含める。「下書きあり」の表示・知らせと、新しい条件で開いたときに
 * 「捨てました」を出すかの判定は、すべてこれで決める（入力中の値の扱いを揃えるため）。
 */
function hasUnloadedChanges(state: {
  conditions: TimelineConditions
  draft: ConditionDraft
  urlIssue: boolean
  entityInput: { value: string; edited: boolean }
  pendingRangeParts: ZonedRangeParts | null
}): boolean {
  const pending = normalizeConditionDraft(state.conditions, state.draft)
  if (!isEmptyConditionDraft(pending)) return true
  // URL の条件が読めないあいだは、既定と同じ値を選び直した下書きも読み込む対象になる。
  if (state.urlIssue && !isEmptyConditionDraft(state.draft)) return true
  if (state.pendingRangeParts) return true
  if (!state.entityInput.edited) return false
  const shown = applyConditionDraft(state.conditions, pending)
  return state.entityInput.value.trim() !== shown.entity || shown.entityMoid !== null
}

export function useTimelineViewController(
  onError: (e: string | null) => void,
  { active = true, onLeaveSaved }: {
    active?: boolean
    /**
     * 保存結果の表示から外れる直前に呼ぶ（4.3）。条件を変えた読み込みと「現在のデータで再集計」のどちらでも呼ぶ。
     * 呼んだ時点ではまだ保存結果の表示のままなので、調査の跡を数えられる。
     */
    onLeaveSaved?: () => void
  } = {},
) {
  const { timeZone } = useTimeZone()
  const [initial] = useState(() => readTimelineHash())
  const [conditions, setConditionsRaw] = useState<TimelineConditions>(
    () => initial?.conditions ?? DEFAULT_TIMELINE_CONDITIONS,
  )
  /** 入口で起点が付いていたか。1023px 以下で一覧を件数の推移より前に置くかを決める（段の入口とは別に持つ）。 */
  const [entryHasAnchor, setEntryHasAnchor] = useState(() => conditions.anchor !== null)
  /** 段の入口（4.1）。保存結果から外れたときは、回数を増やさずに入口だけ移す（4.3）。 */
  const [entry, setEntry] = useState<TimelineEntry>(() => entryFromConditions(conditions))
  const entryRef = useRef(entry)
  entryRef.current = entry
  /** 入口を決め直した回数。最初に開いたとき・URL の取り込み・保存結果・スナップショットの条件で増やす。 */
  const [entryNonce, setEntryNonce] = useState(1)
  const enterWith = useCallback((next: TimelineEntry) => {
    entryRef.current = next
    setEntry(next)
    setEntryNonce((n) => n + 1)
  }, [])
  /**
   * 症状から調査を始めたときの症状（Issue #554）。読み込みの条件ではないので、変えても読み直さない。
   * 条件を変えても残し、閉じるか、症状の無いほかの入口・保存結果で開き直すと外す。URL には条件と一緒に書く。
   */
  const [symptom, setSymptom] = useState<TimelineSymptomId | null>(() => initial?.symptom ?? null)
  const symptomRef = useRef(symptom)
  symptomRef.current = symptom
  /** 症状を取り込んだ回数。パネルはこれが変わったときに、症状の手掛かりのタブを開く（同じ症状を選び直したときも）。 */
  const [symptomNonce, setSymptomNonce] = useState(() => (initial?.symptom ? 1 : 0))
  const adoptSymptom = useCallback((next: TimelineSymptomId | null) => {
    symptomRef.current = next
    setSymptom(next)
    if (next) setSymptomNonce((n) => n + 1)
  }, [])
  const clearSymptom = useCallback(() => adoptSymptom(null), [adoptSymptom])
  /** URL の条件が読めなかった理由。あるあいだは読み込まず、URL も書き換えない（条件を変えると消える）。 */
  const [urlIssue, setUrlIssue] = useState<string | null>(() => initial?.issue ?? null)
  const [entityDraft, setEntityDraft] = useState({ value: conditions.entity, edited: false })
  /** 条件の下書き（6.1）。確定した条件との差分だけを持つ。比べるたびに今の確定した条件で除き直す。 */
  const [draft, setDraft] = useState<ConditionDraft>(EMPTY_CONDITION_DRAFT)
  /** 下書きの期間を決めた時刻。直近 N 時間の端点を条件の欄に出すときの基準にする。 */
  const [draftRangeAtMs, setDraftRangeAtMs] = useState(0)
  /** 新しい条件で開き直して下書きを捨てたか。次に下書きを書くか確定・取り消しで消える。 */
  const [draftDiscarded, setDraftDiscarded] = useState(false)
  /**
   * 下書きを通さずにすぐ読み直した操作の知らせ（拡大・起点、13 章の決定 2）。`seq` は出すたびに増やす。
   * パネルは要確認を付けた時点の `seq` と比べ、新しく出た方を状態の行に出す（利用者の決定 A）。
   */
  const [changeNotice, setChangeNoticeState] = useState<ImmediateChangeNotice | null>(null)
  const changeNoticeSeq = useRef(0)
  const setChangeNotice = useCallback((kind: ImmediateChangeKind | null, leftSaved = false) => {
    if (kind === null) {
      setChangeNoticeState(null)
      return
    }
    changeNoticeSeq.current += 1
    setChangeNoticeState({
      kind,
      text: IMMEDIATE_CHANGE_NOTICES[kind],
      short: IMMEDIATE_CHANGE_SHORT_NOTICES[kind],
      seq: changeNoticeSeq.current,
      leftSaved,
    })
  }, [])
  /** 今までに出した知らせの番号の最大（要確認を付けた時点の番号として、パネルが控える）。 */
  const getChangeNoticeSeq = useCallback(() => changeNoticeSeq.current, [])
  /** 値を変えずに「この期間にする」を押したときの一言（9）。 */
  const [rangeNote, setRangeNote] = useState<string | null>(null)
  const onLeaveSavedRef = useRef(onLeaveSaved)
  onLeaveSavedRef.current = onLeaveSaved
  const [rangeHistory, setRangeHistory] = useState<readonly TimelineRange[]>([])
  const [reloadNonce, setReloadNonce] = useState(0)
  // 期間名と端点を、同じ条件を解決した時点の値として一緒に更新する。
  const [resolvedPeriod, setResolvedPeriod] = useState<ResolvedPeriod>(() => {
    const now = Date.now()
    return { selection: conditions.range, endpoints: resolveTimelineRange(conditions.range, now), resolvedAtMs: now }
  })
  const resolvedRange = resolvedPeriod.endpoints
  const [configDiffQuery, setConfigDiffQuery] = useState<InventoryConfigDiffQuery | null>(null)
  const [data, setData] = useState<IncidentTimelineViewResponse | null>(null)
  /** `data` を取得したときの期間（保存・スナップショットに使う。応答の時刻表記には頼らない）。 */
  const [loadedRange, setLoadedRange] = useState<ResolvedRange | null>(null)
  /** `data` を取得したときに送った本文。スナップショットの保存で、表示中の条件をそのまま送るのに使う。 */
  const [loaded, setLoaded] = useState<{
    request: IncidentTimelineViewRequest
    conditionsKey: string
    period: ResolvedPeriod
  } | null>(null)
  /** 保存済みスナップショットの結果を表示中なら、その内容。あいだは自動の読み込みを止める。 */
  const [savedView, setSavedView] = useState<SavedViewState | null>(null)
  const dataRef = useRef(data)
  dataRef.current = data
  const loadedRef = useRef(loaded)
  loadedRef.current = loaded
  /** 自動更新で裏に読んだ結果と、そのとき表示していた結果（`base`）との違い（Issue #547）。 */
  const [backgroundUpdate, setBackgroundUpdate] = useState<{
    base: IncidentTimelineViewResponse
    update: BackgroundUpdate
  } | null>(null)
  /** 自動更新の裏の読み直しに失敗したときに表示していた結果。表示は消さずに、控えめに知らせる。 */
  const [backgroundFailedBase, setBackgroundFailedBase] = useState<IncidentTimelineViewResponse | null>(null)
  /**
   * 表示中の結果が自動更新で入れ替えたものか（条件は同じで期間が進んだだけ）。真の間は、期間に合わせて取り直す欄
   * （影響範囲・構成の差分・負荷の高い VM・選択期間のアラーム）が前の結果を表示したまま裏で入れ替える。
   * 手の読み込みの結果を表示したら偽に戻す。
   */
  const [quietRefresh, setQuietRefresh] = useState(false)
  /** 最後に手の読み込み（初めの読み込み・条件の変更・更新・タブに戻ったときを含む）を送った時刻。 */
  const lastManualSentAtRef = useRef<number | null>(null)
  /** スナップショットから再集計した経緯。条件の変更・再集計・URL の変更で消える。 */
  const [notice, setNotice] = useState<string | null>(null)
  /** 利用者が条件を決め直した回数。詳細の取得中に条件が変わったかを見分け、古い結果で上書きしないために使う。 */
  const intentRef = useRef(0)
  const savedViewActiveRef = useRef(false)
  savedViewActiveRef.current = savedView !== null
  const snapshotNoticeRef = useRef(notice)
  snapshotNoticeRef.current = notice
  const [settledLoad, setSettledLoad] = useState<{
    key: string
    /** `invalid` は要求を送らなかった（期間・URL の誤り）。 */
    outcome: 'ready' | 'unprocessable' | 'failed' | 'invalid'
  } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<TimelineLoadError | null>(null)
  const [sortOrder, setSortOrderState] = useState<TimelineSortOrder>(readSortOrder)
  const [vcenters, setVcenters] = useState<VCenter[]>([])
  const [vcentersLoaded, setVcentersLoaded] = useState(false)
  const [rangeDraft, setRangeDraft] = useState<{ key: string; parts: ZonedRangeParts } | null>(null)
  const [rangeInputError, setRangeInputError] = useState<string | null>(null)

  /**
   * 確定した条件を変える（確定・拡大・起点・期間を広げる・対象で絞る・スナップショット）。
   * URL の読めなかった部分は、この変更で置き換わる。下書きを書くだけのときは呼ばない。
   */
  const setConditions = useCallback((next: (c: TimelineConditions) => TimelineConditions) => {
    intentRef.current += 1
    setUrlIssue(null)
    setNotice(null)
    // 保存済みの結果の表示中に条件を変えたら、通常の表示（現在のデータ）に戻る。
    // 入口は変えた後の起点で決め直すが、回数は増やさない（段の状態を保つ、4.3）。
    // スナップショットの条件で再集計した入口も、条件を変えたら保存結果の入口から外れる。
    if (savedViewActiveRef.current) onLeaveSavedRef.current?.()
    if (entryRef.current === 'saved') {
      entryRef.current = entryAfterSaved(next(conditionsRef.current))
      setEntry(entryRef.current)
    }
    setSavedView(null)
    setConditionsRaw(next)
  }, [])

  const conditionsRef = useRef(conditions)
  conditionsRef.current = conditions
  const entityDraftRef = useRef(entityDraft)
  entityDraftRef.current = entityDraft
  const activeRef = useRef(active)
  activeRef.current = active

  // ---- 並び順・vCenter 一覧 -------------------------------------------------
  const setSortOrder = useCallback((next: TimelineSortOrder) => {
    setSortOrderState(next)
    try {
      localStorage.setItem(TIMELINE_SORT_ORDER_STORAGE_KEY, next)
    } catch {
      // 保存できなくても表示は変えられる
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    apiGet<unknown>('/api/vcenters')
      .then((raw) => {
        if (!cancelled) {
          setVcenters(asArray<VCenter>(raw))
          setVcentersLoaded(true)
        }
      })
      .catch((e) => {
        if (!cancelled) onError(toErrorMessage(e))
      })
    return () => {
      cancelled = true
    }
  }, [onError])

  // ---- 下書き（6.1） ----------------------------------------------------------
  const draftRef = useRef(draft)
  draftRef.current = draft
  /** 下書きに書く。`update` には、確定した条件に今の下書きを重ねた値も渡す。 */
  const editDraft = useCallback((update: (d: ConditionDraft, shown: TimelineConditions) => ConditionDraft) => {
    const current = draftRef.current
    const updated = update(current, applyConditionDraft(conditionsRef.current, normalizeConditionDraft(conditionsRef.current, current)))
    // 確定した条件と同じ値に戻した項目は、書くときに除く。読むときだけ除くと、拡大・起点で確定した条件が動いたときに
    // 消えたはずの差分が戻ってくる。URL の条件が読めないあいだは除かない（既定と同じ条件を選び直して読み込めるように）。
    const next = urlIssueRef.current ? updated : normalizeConditionDraft(conditionsRef.current, updated)
    draftRef.current = next
    setDraft(next)
    setDraftDiscarded(false)
    setRangeNote(null)
  }, [])
  /**
   * 下書きを通さずに確定した条件を変える（拡大・戻す・起点・期間を広げる・対象で絞る）。変えたあとの確定した条件で
   * 下書きを除き直す（同じ値になった項目と、起点を外して計算できなくなった「起点の前後」を除く）。
   */
  const changeConditionsNow = useCallback((
    update: (c: TimelineConditions) => TimelineConditions,
    { typedRange = 'keep' }: { typedRange?: 'keep' | 'discard' } = {},
  ) => {
    const after = update(conditionsRef.current)
    // 期間の入力欄で入力したが「この期間にする」を押していない値は、入力欄の鍵（今の条件の欄の期間）に結び付いている。
    // 先に扱わないと、確定した条件が動いた時点で鍵が合わなくなって黙って消え、戻したときに古い入力が戻ってくる。
    const typed = typedRange === 'keep' ? rangeEditRef.current : null
    let keepTyped: ZonedRangeParts | null = null
    let typedError: string | null = null
    if (typed?.pendingRangeParts) {
      const resolved = resolveEditedRange(
        typed.pendingRangeParts,
        { parts: typed.derivedParts, from: typed.endpoints.from, to: typed.endpoints.to },
        typed.timeZone,
        '期間の開始と終了の両方を入力してください。',
      )
      if (resolved.ok) {
        // 正しい値は、「この期間にする」を押したのと同じく、固定の期間として下書きへ移す。
        draftRef.current = { ...draftRef.current, range: { kind: 'fixed', from: resolved.from, to: resolved.to } }
        setDraftRangeAtMs(Date.now())
      } else {
        // 誤った値は捨てずに入力欄に残し、理由を出す（確定は、直すまで止まる）。
        keepTyped = typed.pendingRangeParts
        typedError = resolved.message
      }
    }
    const kept = normalizeConditionDraft(after, draftRef.current)
    if (JSON.stringify(kept) !== JSON.stringify(draftRef.current) || typed?.pendingRangeParts) {
      draftRef.current = kept
      setDraft(kept)
    }
    if (typed?.pendingRangeParts || typedRange === 'discard') {
      // 残す入力は、変えたあとの条件の欄の期間に付け替える。
      const key = JSON.stringify(applyConditionDraft(after, kept).range)
      setRangeDraft(keepTyped ? { key, parts: keepTyped } : null)
      if (typedError) setRangeInputError(typedError)
    }
    setRangeNote(null)
    // 捨てた知らせは、読み込みでは消さず、次の操作（確定・すぐ読み直す操作・更新・再集計・閉じる）で消す。
    setDraftDiscarded(false)
    setConditions(() => after)
  }, [setConditions])
  /** 下書きを通さない操作で、下書きの一部の差分を捨てる（6.4）。 */
  const dropDraftFields = useCallback((keys: readonly (keyof ConditionDraft)[]) => {
    const next = Object.fromEntries(Object.entries(draftRef.current).filter(([key]) => !keys.includes(key as keyof ConditionDraft)))
    draftRef.current = next
    setDraft(next)
  }, [])
  const setDraftRange = useCallback((range: DraftRange) => {
    setRangeInputError(null)
    setDraftRangeAtMs(Date.now())
    editDraft((d) => ({ ...d, range }))
  }, [editDraft])

  /** 対象の欄の入力を、下書きの対象にする（元の名前に書き戻した場合も、手入力に切り替えて moid を外す）。 */
  const entityInputToDraft = useCallback((value: string) => {
    const entity = value.trim()
    editDraft((d, shown) => (entity !== shown.entity || shown.entityMoid ? { ...d, target: { entity, entityMoid: null } } : d))
  }, [editDraft])

  // ---- 対象の検索欄: 入力が止まってから下書きに書く -----------------------------
  const setEntityInput = useCallback((value: string) => {
    setEntityDraft({ value, edited: true })
  }, [])

  useEffect(() => {
    if (!entityDraft.edited) return
    const timer = setTimeout(() => {
      entityInputToDraft(entityDraft.value)
      setEntityDraft({ value: entityDraft.value, edited: false })
    }, TIMELINE_ENTITY_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [entityDraft, entityInputToDraft])

  // ---- 読み込み（1 本ずつ・最新の条件だけ） ------------------------------------
  const jobCounterRef = useRef(0)
  const desiredRef = useRef<Job | null>(null)
  const sentIdRef = useRef(0)
  const runningRef = useRef(false)
  const mountedRef = useRef(true)
  const lastKeyRef = useRef<string | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const pump = useCallback(async () => {
    if (runningRef.current) return
    runningRef.current = true
    try {
      while (desiredRef.current && desiredRef.current.id !== sentIdRef.current) {
        const job = desiredRef.current
        sentIdRef.current = job.id
        if (!job.body) continue
        const isCurrent = () => desiredRef.current?.id === job.id && mountedRef.current
        if (!job.background) {
          lastManualSentAtRef.current = Date.now()
          // 手の読み込みでは、期間に合わせて取り直す欄も今までどおり読み込み中・更新中を出す。
          setQuietRefresh(false)
        }
        try {
          // 自動の読み直しは 503 を再試行しない（集計の枠を書き出し・チャットと共有するので、空けて次の間隔に回す）。
          const res = await postIncidentTimelineView(job.body, job.abort.signal, { retryBusy: !job.background })
          if (isCurrent()) {
            setBackgroundFailedBase(null)
            const shown = dataRef.current
            if (job.background && shown && job.background.hold()) {
              // 調査の途中は画面を書き換えず、新しい出来事を数えて知らせるだけにする。
              setBackgroundUpdate({ base: shown, update: describeBackgroundUpdate(shown, res) })
              continue
            }
            setBackgroundUpdate(null)
            setQuietRefresh(job.background !== undefined)
            setData(res)
            setLoadedRange({ from: job.body.from, to: job.body.to })
            setLoaded({ request: job.body, conditionsKey: job.conditionsKey, period: job.period })
            setError(null)
            setSettledLoad({ key: job.loadKey, outcome: 'ready' })
            if (job.background) {
              // 読み込みの effect を通らないので、条件の欄の期間と構成の差分の期間もここで合わせる。
              setResolvedPeriod(job.period)
              setConfigDiffQuery(job.background.configDiffQuery)
            }
          }
        } catch (e) {
          if (e instanceof TimelineRequestSupersededError) continue
          if (isCurrent() && job.background) {
            // 混み合い（503）は利用者の操作のせいではないので、知らせずに次の間隔に回す。
            if (e instanceof TimelineBusyError) continue
            // 自動更新の失敗では、表示中の結果・エラー・段の状態に触れない（毎回大きなエラーを出さない）。
            setBackgroundUpdate(null)
            setBackgroundFailedBase(dataRef.current)
            continue
          }
          if (isCurrent()) {
            setBackgroundUpdate(null)
            setBackgroundFailedBase(null)
            setQuietRefresh(false)
            setData(null)
            setLoadedRange(null)
            setLoaded(null)
            setError(toLoadError(e))
            setSettledLoad({
              key: job.loadKey,
              outcome: e instanceof ApiError && e.status === 422 ? 'unprocessable' : 'failed',
            })
          }
        }
      }
    } finally {
      runningRef.current = false
      if (mountedRef.current) setLoading(false)
    }
  }, [])

  // ---- URL との同期 -----------------------------------------------------------
  /** 直近に予約した条件（`reloadNonce` を除く）。戻ったときの読み直しが二重にならないよう見分ける。 */
  const scheduledConditionsRef = useRef<string | null>(null)
  /** 最後に要求した読み込み条件の鍵。応答の成否にかかわらず、条件を変えた時点で変わる。 */
  const [requestedConditionsKey, setRequestedConditionsKey] = useState<string | null>(null)

  const isTimelineHash = () => parseAppHash(window.location.hash).tab === 'timeline'
  const urlIssueRef = useRef(urlIssue)
  urlIssueRef.current = urlIssue

  const lastHashWrite = useRef<{ oldURL: string; newURL: string } | null>(null)
  const writeHash = useCallback((next: TimelineConditions) => {
    const oldURL = window.location.href
    replaceTimelineHash(next, symptomRef.current)
    const newURL = window.location.href
    if (oldURL !== newURL) lastHashWrite.current = { oldURL, newURL }
  }, [])

  /**
   * 新しい条件で開き直したとき（URL の取り込み・スナップショット）に下書きを捨てる（6.4）。
   * 捨てた下書きがあれば、条件の欄で知らせる。
   */
  const dropDraftForNewEntry = useCallback(() => {
    const pending = hasUnloadedChanges({
      conditions: conditionsRef.current,
      draft: draftRef.current,
      urlIssue: urlIssueRef.current !== null,
      entityInput: entityDraftRef.current,
      pendingRangeParts: rangeEditRef.current.pendingRangeParts,
    })
    draftRef.current = EMPTY_CONDITION_DRAFT
    setDraft(EMPTY_CONDITION_DRAFT)
    setRangeDraft(null)
    setDraftDiscarded(pending)
    setChangeNotice(null)
  }, [setChangeNotice])

  /** URL の条件を取り込む。条件が変わったら true。 */
  const adoptFromLocation = useCallback((fromNavigation = false): boolean => {
    if (!isTimelineHash()) return false
    const incoming = readTimelineHash()
    if (!incoming) {
      // タブ切り替えで `#/timeline` に戻った。持っている条件を URL に書き直す
      if (!urlIssueRef.current) writeHash(conditionsRef.current)
      return false
    }
    const sameConditions =
      buildTimelineHash(incoming.conditions) === buildTimelineHash(conditionsRef.current) &&
      incoming.issue === urlIssueRef.current
    // 同じ条件なら、症状が変わったとき（と、症状のある URL を開き直したとき）だけ取り込む。条件が変わったら URL のとおりにする
    if (!sameConditions || incoming.symptom !== symptomRef.current || (fromNavigation && incoming.symptom)) {
      adoptSymptom(incoming.symptom)
    }
    if (sameConditions && !fromNavigation) return false
    setEntryHasAnchor(incoming.conditions.anchor !== null)
    if (sameConditions && !savedViewActiveRef.current && !snapshotNoticeRef.current) {
      return false
    }
    enterWith(entryFromConditions(incoming.conditions))
    intentRef.current += 1
    setSavedView(null)
    setNotice(null)
    dropDraftForNewEntry()
    setConditionsRaw(incoming.conditions)
    setUrlIssue(incoming.issue)
    setEntityDraft({ value: incoming.conditions.entity, edited: false })
    setRangeHistory([])
    setRangeInputError(null)
    return true
  }, [writeHash, enterWith, dropDraftForNewEntry, adoptSymptom])

  useEffect(() => {
    const onHashChange = (event: HashChangeEvent) => {
      const currentURL = window.location.href
      const previousWrite = lastHashWrite.current
      if (event.newURL && event.newURL !== currentURL) {
        // 古い通知を捨てる際、現 URL の書き戻し通知がまだ待機中なら記録を残す。
        if (previousWrite?.newURL !== currentURL) lastHashWrite.current = null
        return
      }
      lastHashWrite.current = null
      // happy-dom は replaceState でも hashchange を送るので、書き戻しの通知は取り込まない。
      if (previousWrite && previousWrite.oldURL === event.oldURL && previousWrite.newURL === event.newURL) return
      adoptFromLocation(true)
    }
    // ブラウザの履歴移動では hashchange より先に popstate が届く。
    // 記録を消して、利用者が移動した先を自分の書き戻しと誤認しない。
    const onPopState = () => {
      lastHashWrite.current = null
      adoptFromLocation(true)
    }
    window.addEventListener('hashchange', onHashChange)
    window.addEventListener('popstate', onPopState)
    return () => {
      window.removeEventListener('hashchange', onHashChange)
      window.removeEventListener('popstate', onPopState)
    }
  }, [adoptFromLocation])

  // 別のタブから戻ったとき（読み込みの effect より先に評価して、戻る前に予約済みだったかを見分ける）: URL（他タブからの入口リンク）を取り込む。条件が変わったなら、それで 1 回読み込む。
  // 変わっていないときは、直近 N 時間のときだけ読み直す（固定の期間の結果は古くならない）
  const skipUrlWriteRef = useRef(false)
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) {
      skipUrlWriteRef.current = true
      const changed = adoptFromLocation()
      const alreadyScheduled =
        scheduledConditionsRef.current === JSON.stringify({ conditions: conditionsRef.current, urlIssue: urlIssueRef.current })
      if (!changed && conditionsRef.current.range.mode === 'rolling' && alreadyScheduled) {
        setReloadNonce((n) => n + 1)
      }
    }
    wasActiveRef.current = active
  }, [active, adoptFromLocation])

  // 表示に切り替わった直後は、URL に別タブからの入口リンクの条件が来ているかもしれない。
  // 持っている条件で上書きする前に取り込む（取り込みは上の effect で行い、そのコミットでは書き込まない）
  useEffect(() => {
    if (skipUrlWriteRef.current) {
      skipUrlWriteRef.current = false
      return
    }
    // URL が読めなかったあいだは書き換えない（共有リンクの条件を消さない）
    if (active && !urlIssue && isTimelineHash()) writeHash(conditions)
  }, [active, conditions, urlIssue, writeHash, symptom])

  const loadKey = useMemo(
    () => JSON.stringify({ conditions, urlIssue, reloadNonce }),
    [conditions, urlIssue, reloadNonce],
  )
  const loadKeyRef = useRef(loadKey)
  loadKeyRef.current = loadKey

  useEffect(() => {
    if (!active) return
    // 保存済みの結果を表示しているあいだは読み込まない（再集計か条件の変更で外れたときに読む）
    if (savedViewActiveRef.current) return
    // StrictMode の二重実行や、同じ条件での再実行で同じ要求を重ねない（更新ボタンは reloadNonce で変わる）
    if (lastKeyRef.current === loadKey) return
    lastKeyRef.current = loadKey
    const current = conditionsRef.current
    const conditionsKey = JSON.stringify({ conditions: current, urlIssue })
    scheduledConditionsRef.current = conditionsKey
    setRequestedConditionsKey(conditionsKey)
    // 前の要求の再試行待ちは、新しい条件を待たせないよう中断する
    desiredRef.current?.abort.abort()
    const abort = new AbortController()
    const now = Date.now()
    const range = resolveTimelineRange(current.range, now)
    const period = { selection: current.range, endpoints: range, resolvedAtMs: now }
    setResolvedPeriod(period)
    setSettledLoad(null)
    const invalid = urlIssue ?? validateApiRange(range)
    // 構成の差分には、タイムラインの要求と同じ対象・期間を渡す。
    setConfigDiffQuery(invalid ? null : configDiffQueryFor(current, range))
    if (invalid) {
      desiredRef.current = { id: ++jobCounterRef.current, loadKey, conditionsKey, body: null, period, abort }
      setSettledLoad({ key: loadKey, outcome: 'invalid' })
      setData(null)
      setLoadedRange(null)
      setLoaded(null)
      setError({ kind: 'invalid', message: invalid })
      void pump()
      return
    }
    desiredRef.current = {
      id: ++jobCounterRef.current,
      loadKey,
      conditionsKey,
      body: buildViewRequest(current, range),
      period,
      abort,
    }
    // 前の条件のエラーを残さない（次の結果かエラーが来るまで読み込み中として見せる）
    setError(null)
    setLoading(true)
    void pump()
  }, [active, loadKey, pump, urlIssue, savedView])

  // ---- 条件の変更 -------------------------------------------------------------
  // 条件の欄の操作は下書きに書く（6.1）。読み込みは commitDraft() で確定したときだけ。
  const selectRollingPreset = useCallback(
    (durationMs: number) => setDraftRange({ kind: 'rolling', durationMs }),
    [setDraftRange],
  )

  /** 起点の前後のプリセット。値は確定するときに、その時点の起点から計算する。 */
  const selectAnchorWindow = useCallback(
    (halfWidthMs: number) => setDraftRange({ kind: 'anchorWindow', halfWidthMs }),
    [setDraftRange],
  )

  /** 期間を固定して下書きに書く（「この期間にする」と同じ）。 */
  const setFixedRange = useCallback(
    (range: ResolvedRange) => setDraftRange({ kind: 'fixed', from: range.from, to: range.to }),
    [setDraftRange],
  )

  /** 件数の推移で選んだ範囲へ拡大する（下書きを通さない）。条件が変わる（読み直す）ときは true を返す。 */
  const zoomTo = useCallback((range: ResolvedRange) => {
    const current = conditionsRef.current.range
    const leftSaved = savedViewActiveRef.current
    const changed = leftSaved || current.mode !== 'fixed' || current.from !== range.from || current.to !== range.to
    setRangeInputError(null)
    setRangeHistory((h) => [...h, conditionsRef.current.range])
    changeConditionsNow((c) => ({ ...c, range: { mode: 'fixed', from: range.from, to: range.to } }))
    if (changed) setChangeNotice('zoom', leftSaved)
    return changed
  }, [changeConditionsNow, setChangeNotice])

  const undoZoom = useCallback(() => {
    const previous = rangeHistory[rangeHistory.length - 1]
    if (!previous) return
    setRangeInputError(null)
    const leftSaved = savedViewActiveRef.current
    setRangeHistory((h) => h.slice(0, -1))
    changeConditionsNow((c) => ({ ...c, range: previous }))
    setChangeNotice('undoZoom', leftSaved)
  }, [rangeHistory, changeConditionsNow, setChangeNotice])

  /** 広げた期間ですぐ読み直し、下書きの期間の差分は捨てる（6.4）。 */
  const applyWidenedRange = useCallback((nextRange: TimelineRange) => {
    setRangeInputError(null)
    setRangeHistory([])
    if (draftRef.current.range) dropDraftFields(['range'])
    setChangeNotice(null)
    // 下書きの期間の差分を捨てる操作なので、入力中の期間も捨てる（6.4）。
    changeConditionsNow((c) => ({ ...c, range: nextRange }), { typedRange: 'discard' })
  }, [changeConditionsNow, dropDraftFields, setChangeNotice])

  /** 0 件のときの「期間を広げる」。すぐ読み直し、下書きの期間の差分は捨てる（6.4）。 */
  const widen = useCallback(() => {
    const range = conditionsRef.current.range
    const nextRange: TimelineRange = (() => {
      if (range.mode === 'rolling') {
        // 直近 N 時間は、次のプリセット（1 → 6 → 24 時間）へ。24 時間を超えるときだけ固定の期間にする
        const next = TIMELINE_ROLLING_PRESETS.find((p) => p.durationMs > range.durationMs)
        if (next) return { mode: 'rolling', durationMs: next.durationMs }
      }
      const widened = widenRange(resolveTimelineRange(range, Date.now()), range)
      return { mode: 'fixed', from: widened.from, to: widened.to }
    })()
    applyWidenedRange(nextRange)
  }, [applyWidenedRange])

  /** 症状の案内の「期間を前へ広げる」。終わりを保ち、始まりだけを広げる（`widenRangeBackward`）。上限なら何もしない。 */
  const widenBackward = useCallback(() => {
    const nextRange = widenRangeBackward(conditionsRef.current.range, Date.now())
    if (nextRange) applyWidenedRange(nextRange)
  }, [applyWidenedRange])

  const draftConditions = useMemo(
    () => applyConditionDraft(conditions, normalizeConditionDraft(conditions, draft)),
    [conditions, draft],
  )
  const pendingDraft = useMemo(() => normalizeConditionDraft(conditions, draft), [conditions, draft])
  // 条件の欄の期間（表示・入力欄・「この期間にする」の基準）。下書きに期間があれば、その期間。
  const draftPeriod: ResolvedPeriod = useMemo(() => {
    if (!pendingDraft.range) return resolvedPeriod
    const selection = draftConditions.range
    return { selection, endpoints: resolveTimelineRange(selection, draftRangeAtMs), resolvedAtMs: draftRangeAtMs }
  }, [pendingDraft.range, draftConditions.range, draftRangeAtMs, resolvedPeriod])
  const rangeKey = JSON.stringify(draftConditions.range)
  const derivedParts = useMemo(
    () => zonedRangePartsFromUtcIsoEndpoints(draftPeriod.endpoints.from, draftPeriod.endpoints.to, timeZone),
    [draftPeriod, timeZone],
  )
  const rangeParts = rangeDraft && rangeDraft.key === rangeKey ? rangeDraft.parts : derivedParts
  /** 期間の入力欄で入力したが「この期間にする」をまだ押していない値（5）。確定のときに下書きへ書く。 */
  const pendingRangeParts = rangeDraft && rangeDraft.key === rangeKey && JSON.stringify(rangeDraft.parts) !== JSON.stringify(derivedParts)
    ? rangeDraft.parts
    : null
  const rangeEditRef = useRef({ pendingRangeParts, derivedParts, endpoints: draftPeriod.endpoints, timeZone })
  rangeEditRef.current = { pendingRangeParts, derivedParts, endpoints: draftPeriod.endpoints, timeZone }

  /** 期間の入力欄の編集。確定は {@link applyRangeParts}（「この期間にする」ボタンか Enter）で行う。 */
  const setRangeParts = useCallback(
    (next: ZonedRangeParts) => {
      setRangeDraft({ key: rangeKey, parts: next })
      setRangeInputError(null)
      setRangeNote(null)
    },
    [rangeKey],
  )

  /**
   * 入力欄の期間を、固定の期間として下書きに書く（「この期間にする」）。編集していない側は、条件の欄の期間の時刻
   * （秒を含む）をそのまま使う（入力欄は分までしか持たないので、通すと秒が落ちる）。
   */
  const applyRangeParts = useCallback(() => {
    // 編集していない側は今の期間の端点をそのまま使い、組み直しと拒否は編集した側だけにかける
    const next = resolveEditedRange(
      rangeParts,
      { parts: derivedParts, from: draftPeriod.endpoints.from, to: draftPeriod.endpoints.to },
      timeZone,
      '期間の開始と終了の両方を入力してください。',
    )
    if (!next.ok) {
      setRangeInputError(next.message)
      return
    }
    setRangeDraft(null)
    const shown = draftConditions.range
    if (shown.mode === 'fixed' && shown.from === next.from && shown.to === next.to) {
      // 何も変わらないときは、黙っていないで一言出す（9）。
      setRangeNote('期間は変わっていません。')
      return
    }
    setFixedRange(next)
  }, [rangeParts, derivedParts, draftPeriod, timeZone, setFixedRange, draftConditions.range])

  const setVcenterId = useCallback((vcenterId: string) => {
    editDraft((d, shown) => ({
      ...d,
      vcenterId,
      // 別の vCenter にしたら moid を外す（moid は vCenter が分かるときだけ使う）。
      ...(vcenterId !== shown.vcenterId && shown.entityMoid ? { target: { entity: shown.entity, entityMoid: null } } : {}),
    }))
  }, [editDraft])
  const setMinScore = useCallback((minScore: number) => editDraft((d) => ({ ...d, minScore })), [editDraft])
  const setCpuThreshold = useCallback(
    (cpuThresholdPct: number) => editDraft((d) => ({ ...d, cpuThresholdPct })),
    [editDraft],
  )
  const setMemoryThreshold = useCallback(
    (memoryThresholdPct: number) => editDraft((d) => ({ ...d, memoryThresholdPct })),
    [editDraft],
  )
  /** 起点を付ける・外す（下書きを通さずにすぐ読み直す。期間は変わらない、6.4）。 */
  const setAnchor = useCallback(
    (anchor: string | null) => {
      // 行の時刻は Z の無い表記のことがあるので、UTC の ISO 8601 にそろえて持つ
      const ms = anchor === null ? NaN : parseApiUtcInstantMs(anchor)
      const next = Number.isFinite(ms) ? new Date(ms).toISOString() : null
      // 起点を外すと、下書きの「起点の前後」は計算できなくなるので、除き直しで捨てる（changeConditionsNow）。
      const leftSaved = savedViewActiveRef.current
      changeConditionsNow((c) => ({ ...c, anchor: next }))
      setChangeNotice(next === null ? 'clearAnchor' : 'anchor', leftSaved)
    },
    [changeConditionsNow, setChangeNotice],
  )

  /** 種別の切り替え（下書き）。最後の 1 つは外せない。 */
  const toggleSource = useCallback((kind: TimelineSourceKind) => {
    editDraft((d, shown) => {
      const has = shown.sources.includes(kind)
      if (has && shown.sources.length === 1) return d
      const next = has ? shown.sources.filter((k) => k !== kind) : [...shown.sources, kind]
      return { ...d, sources: TIMELINE_SOURCE_KINDS.filter((k) => next.includes(k)) }
    })
  }, [editDraft])

  /**
   * 対象で絞る（下書きを通さずにすぐ読み直す、検索欄の待ち時間も待たない）。moid は vCenter が分かるときだけ使う。
   * 下書きの対象（と vCenter を決めたときは vCenter）の差分は捨て、ほかの差分は残す（6.4）。
   */
  const filterByEntity = useCallback((entityName: string, vcenterId?: string | null, entityMoid?: string | null) => {
    const entity = entityName.trim()
    setEntityDraft({ value: entity, edited: false })
    dropDraftFields(vcenterId ? ['target', 'vcenterId'] : ['target'])
    setChangeNotice(null)
    changeConditionsNow((c) => ({
      ...c,
      vcenterId: vcenterId || c.vcenterId,
      entity,
      entityMoid: vcenterId ? entityMoid?.trim() || null : null,
    }))
  }, [changeConditionsNow, dropDraftFields, setChangeNotice])

  /**
   * 対象で絞る操作を下書きに入れる（調査の跡があるとき、6.4）。入れたあとに下書きがあれば true を返す
   * （もう絞っている対象を選んだときは、下書きが空のままなので false）。
   */
  const draftEntity = useCallback((entityName: string, vcenterId?: string | null, entityMoid?: string | null): boolean => {
    const entity = entityName.trim()
    setEntityDraft({ value: entity, edited: false })
    editDraft((d, shown) => ({
      ...d,
      ...(vcenterId ? { vcenterId } : {}),
      target: { entity, entityMoid: vcenterId || shown.vcenterId ? (vcenterId ? entityMoid?.trim() || null : null) : null },
    }))
    return !isEmptyConditionDraft(normalizeConditionDraft(conditionsRef.current, draftRef.current))
  }, [editDraft])

  /** moid の指定を外す（下書き）。 */
  const clearEntity = useCallback(() => {
    setEntityDraft({ value: '', edited: false })
    editDraft((d) => ({ ...d, target: { entity: '', entityMoid: null } }))
  }, [editDraft])

  /**
   * 下書きを確定して読み込む（「この条件で読み込む」）。対象の欄の待ち時間の途中の入力も、先に下書きへ書く。
   * 確定した条件が変わったら true を返す（要確認を付けるかはパネルが決める、6.3）。
   */
  const commitDraft = useCallback((): boolean => {
    // 入力したが「この期間にする」を押していない期間も、同じ経路で下書きへ書く。誤った値なら確定を止める（5）。
    const rangeEdit = rangeEditRef.current
    if (rangeEdit.pendingRangeParts) {
      const resolved = resolveEditedRange(
        rangeEdit.pendingRangeParts,
        { parts: rangeEdit.derivedParts, from: rangeEdit.endpoints.from, to: rangeEdit.endpoints.to },
        rangeEdit.timeZone,
        '期間の開始と終了の両方を入力してください。',
      )
      if (!resolved.ok) {
        setRangeInputError(resolved.message)
        return false
      }
      setDraftRangeAtMs(Date.now())
      editDraft((d) => ({ ...d, range: { kind: 'fixed', from: resolved.from, to: resolved.to } }))
    }
    const typed = entityDraftRef.current
    if (typed.edited) {
      entityInputToDraft(typed.value)
      setEntityDraft({ value: typed.value, edited: false })
    }
    const current = conditionsRef.current
    const pending = normalizeConditionDraft(current, draftRef.current)
    const next = applyConditionDraft(current, pending)
    draftRef.current = EMPTY_CONDITION_DRAFT
    setDraft(EMPTY_CONDITION_DRAFT)
    setDraftDiscarded(false)
    setRangeDraft(null)
    setRangeInputError(null)
    setRangeNote(null)
    // URL の条件が読めなかったときは、既定と同じ条件を選び直しても読み込む（読めなかった部分を置き換える）。
    if (JSON.stringify(next) === JSON.stringify(current) && !urlIssueRef.current) return false
    // 期間が変わったときだけ拡大の履歴を消す（拡大の範囲が新しい期間の外になるため、6.3）。
    if (JSON.stringify(next.range) !== JSON.stringify(current.range)) setRangeHistory([])
    setChangeNotice(null)
    setConditions(() => next)
    return true
  }, [entityInputToDraft, setConditions, editDraft, setChangeNotice])

  /** 下書きを捨てる（「変更を取り消す」）。 */
  const discardDraft = useCallback(() => {
    draftRef.current = EMPTY_CONDITION_DRAFT
    setDraft(EMPTY_CONDITION_DRAFT)
    setDraftDiscarded(false)
    setRangeDraft(null)
    setRangeInputError(null)
    setRangeNote(null)
    setEntityDraft({ value: conditionsRef.current.entity, edited: false })
  }, [])

  /** 「読み込んでいなかった変更を捨てました」を閉じる（4）。 */
  const dismissDraftDiscarded = useCallback(() => setDraftDiscarded(false), [])

  const refresh = useCallback(() => {
    // 保存済みの結果の表示中は「更新」で現在のデータに入れ替えない（再集計は専用の操作）
    if (savedViewActiveRef.current) return
    // スナップショットの条件で再集計した入口は、注記を消すのと一緒に入口も起点付きか直接開くへ移す
    // （回数は増やさない）。注記と入口を揃え、同じ条件の URL へ戻ったときの判定を食い違わせない。
    if (entryRef.current === 'saved') {
      entryRef.current = entryAfterSaved(conditionsRef.current)
      setEntry(entryRef.current)
    }
    setNotice(null)
    setChangeNotice(null)
    setDraftDiscarded(false)
    setReloadNonce((n) => n + 1)
  }, [setChangeNotice])

  /**
   * 自動更新の読み直し（Issue #547）。直近 N 時間で、今の条件の結果を表示しているときだけ、裏で同じ条件を読み直す。
   * `reloadNonce` を変えないので、読み込み中・要確認・段の状態は替わらない。要求は「更新」と同じ列（1 本ずつ）に並べ、
   * 送信中（手の操作の読み込みを含む）は追い越さずに何もしない。あとから手の操作の要求が来たら、この応答は捨てる。
   * `hold` は応答が届いたときに呼び、真なら結果を入れ替えずに新しい出来事を数えるだけにする（調査の途中）。
   * `block` が真（書き出し中・ダイアログを開いているなど）のときは送らない（集計の枠を取り合わない）。
   * 手の読み込みを送ってから `intervalMs` が経っていないときも送らない（手で読んだ直後に自動が続かない）。
   */
  const backgroundReload = useCallback(({ hold, block, intervalMs }: {
    hold: () => boolean
    block: () => boolean
    intervalMs: number
  }) => {
    if (!activeRef.current || savedViewActiveRef.current || urlIssueRef.current !== null) return
    const lastManual = lastManualSentAtRef.current
    // タイマーと読み込みの送信のずれを見込んで、間隔の 1 割（1 秒以上）までは経ったものとみなす。
    if (lastManual !== null && Date.now() - lastManual < intervalMs - Math.max(1000, intervalMs / 10)) return
    if (block()) return
    const current = conditionsRef.current
    if (current.range.mode !== 'rolling') return
    if (runningRef.current || (desiredRef.current && desiredRef.current.id !== sentIdRef.current)) return
    // 読み込みの effect がまだ今の条件を予約していない（条件を変えた直後）ときも送らない。
    if (lastKeyRef.current !== loadKeyRef.current) return
    const conditionsKey = JSON.stringify({ conditions: current, urlIssue: null })
    if (dataRef.current === null || loadedRef.current?.conditionsKey !== conditionsKey) return
    const now = Date.now()
    const range = resolveTimelineRange(current.range, now)
    if (validateApiRange(range)) return
    desiredRef.current = {
      id: ++jobCounterRef.current,
      loadKey: loadKeyRef.current,
      conditionsKey,
      body: buildViewRequest(current, range),
      period: { selection: current.range, endpoints: range, resolvedAtMs: now },
      abort: new AbortController(),
      background: { hold, configDiffQuery: configDiffQueryFor(current, range) },
    }
    void pump()
  }, [pump])

  /** 保存済みスナップショットの期間と vCenter を条件に反映する（対象・起点は外す）。 */
  const applySnapshotConditions = useCallback(
    (range: ResolvedRange, vcenterId: string) => {
      dropDraftForNewEntry()
      adoptSymptom(null)
      setEntityDraft({ value: '', edited: false })
      setRangeHistory([])
      setRangeInputError(null)
      setConditions((c) => ({
        ...c,
        range: { mode: 'fixed', from: range.from, to: range.to },
        vcenterId,
        entity: '',
        entityMoid: null,
        anchor: null,
      }))
      setEntryHasAnchor(false)
      setNotice(SNAPSHOT_REAGGREGATED_NOTICE)
      setReloadNonce((n) => n + 1)
      enterWith('saved')
    },
    [setConditions, enterWith, dropDraftForNewEntry, adoptSymptom],
  )

  /**
   * 保存済みスナップショットの結果をそのまま表示する。条件は保存時の `view_request` に合わせる
   * （URL にも反映）。進行中の読み込みは捨て、現在のデータは取りに行かない。
   */
  const showSavedResult = useCallback(
    (saved: Omit<SavedViewState, 'range'>, request: SavedIncidentTimelineViewRequest) => {
      const conditions = conditionsFromViewRequest(request)
      intentRef.current += 1
      desiredRef.current?.abort.abort()
      desiredRef.current = null
      lastKeyRef.current = null
      // 外したあとに、開く前の別の条件の結果が出ないよう、通常の表示の結果も捨てる
      setData(null)
      setLoadedRange(null)
      setLoaded(null)
      setNotice(null)
      dropDraftForNewEntry()
      adoptSymptom(null)
      setEntityDraft({ value: conditions.entity, edited: false })
      setRangeHistory([])
      setRangeInputError(null)
      setUrlIssue(null)
      setEntryHasAnchor(conditions.anchor !== null)
      enterWith('saved')
      setConditionsRaw(conditions)
      if (conditions.range.mode !== 'fixed') return
      const range = { from: conditions.range.from, to: conditions.range.to }
      // 読み込みの effect は保存済みの表示中は動かないので、条件バーの期間（表示・入力欄・「適用」の基準）は
      // ここで保存した期間に合わせる。入力途中の値も捨てる
      setResolvedPeriod({ selection: conditions.range, endpoints: range, resolvedAtMs: Date.now() })
      setConfigDiffQuery(configDiffQueryFor(conditions, range))
      setRangeDraft(null)
      // 保存結果から外れたとき、開く前の条件の鍵を一度だけ返さないよう、要求した条件の鍵も捨てる
      // （外れたあとは、鍵が無い状態から次に読む条件の鍵へ 1 度だけ替わる）。
      setRequestedConditionsKey(null)
      setSavedView({ ...saved, range })
      setLoading(false)
    },
    [enterWith, dropDraftForNewEntry, adoptSymptom],
  )

  /** 保存時の `view_request` の条件へ戻して、現在のデータで集計し直す（保存済みの結果の表示ではないとき）。 */
  const applyViewRequest = useCallback(
    (request: SavedIncidentTimelineViewRequest, options: { notice?: string } = {}) => {
      const conditions = conditionsFromViewRequest(request)
      dropDraftForNewEntry()
      adoptSymptom(null)
      setEntityDraft({ value: conditions.entity, edited: false })
      setRangeHistory([])
      setRangeInputError(null)
      setEntryHasAnchor(conditions.anchor !== null)
      setConditions(() => conditions)
      setNotice(options.notice ?? SNAPSHOT_REAGGREGATED_NOTICE)
      setReloadNonce((n) => n + 1)
      // 保存結果の入口（4.1 の優先 1）。起点が付いていても保存結果の入口にする。
      enterWith('saved')
    },
    [setConditions, enterWith, dropDraftForNewEntry, adoptSymptom],
  )

  /** 保存済みの結果の表示をやめ、同じ条件で現在のデータを読み直す。下書きは残す（6.4）。 */
  const reaggregate = useCallback(() => {
    if (savedViewActiveRef.current) onLeaveSavedRef.current?.()
    intentRef.current += 1
    lastKeyRef.current = null
    // 保存結果から外れたときは、起点で入口を決め直すが、回数は増やさない（段の状態を保つ、4.3）。
    entryRef.current = entryAfterSaved(conditionsRef.current)
    setEntry(entryRef.current)
    setSavedView(null)
    setNotice(null)
    setChangeNotice(null)
    setDraftDiscarded(false)
    setReloadNonce((n) => n + 1)
  }, [setChangeNotice])

  const showingSaved = savedView !== null

  /** 現在の「利用者の意図」の通し番号。取得の前後で変わっていたら、取得した内容は使わない。 */
  const getIntent = useCallback(() => intentRef.current, [])

  return {
    notice,
    entry,
    entryNonce,
    entryHasAnchor,
    getIntent,
    savedView,
    showSavedResult,
    applyViewRequest,
    reaggregate,
    timeZone,
    /** 確定した条件（URL と読み込みに使う）。 */
    conditions,
    /** 確定した条件に下書きを重ねたもの（条件の欄に出す、6.1）。 */
    draftConditions,
    /** 確定した条件との差分だけにした下書き。 */
    draft: pendingDraft,
    /** 下書きがあるか（対象の欄の待ち時間の途中の入力も含む）。 */
    hasDraft: hasUnloadedChanges({ conditions, draft, urlIssue: urlIssue !== null, entityInput: entityDraft, pendingRangeParts }),
    commitDraft,
    discardDraft,
    draftDiscardedNotice: draftDiscarded ? DRAFT_DISCARDED_NOTICE : null,
    dismissDraftDiscarded,
    /** すぐ読み直した操作の知らせ（`seq` は出した順の番号）。 */
    changeNotice,
    getChangeNoticeSeq,
    /** 値を変えずに「この期間にする」を押したときの一言（9）。 */
    rangeNote,
    /** 期間の入力欄で入力したが「この期間にする」を押していない値。下書きの知らせに出す。 */
    pendingRangeParts,
    draftPeriod,
    entityInput: entityDraft.value,
    entityInputEdited: entityDraft.edited,
    setEntityInput,
    rangeParts,
    setRangeParts,
    applyRangeParts,
    urlIssue,
    /** 症状から始めたときの症状の id（Issue #554）。 */
    symptom,
    symptomNonce,
    clearSymptom,
    vcentersLoaded,
    rangeInputError,
    resolvedPeriod,
    resolvedRange,
    configDiffQuery,
    canUndoZoom: rangeHistory.length > 0,
    selectRollingPreset,
    selectAnchorWindow,
    setFixedRange,
    zoomTo,
    undoZoom,
    widen,
    widenBackward,
    // 幅は直近 N 時間なら長さ、固定なら端の差で決まり、今の時刻に依らない
    canWidenBackward: widenRangeBackward(conditions.range, 0) !== null,
    setVcenterId,
    setMinScore,
    setCpuThreshold,
    setMemoryThreshold,
    setAnchor,
    toggleSource,
    filterByEntity,
    draftEntity,
    clearEntity,
    refresh,
    backgroundReload,
    /** 自動更新で裏に読んだ結果に新しい出来事があるときの知らせ（表示中の結果に対するものだけ）。 */
    autoRefreshUpdate: !savedView && !loading && backgroundUpdate && backgroundUpdate.base === data
      && backgroundUpdate.update.kind !== 'none' ? backgroundUpdate.update : null,
    /** 自動更新の裏の読み直しに失敗し、前の結果を表示したままか。 */
    autoRefreshFailed: !savedView && !loading && data !== null && backgroundFailedBase === data,
    /** 表示中の結果が自動更新で入れ替えたものか。期間に合わせて取り直す欄は、前の結果を表示したまま裏で入れ替える。 */
    quietRefresh: !savedView && quietRefresh,
    applySnapshotConditions,
    data: savedView ? savedView.result : data,
    loadedRange: savedView ? savedView.range : loadedRange,
    loadedPeriod: savedView ? resolvedPeriod : loaded?.period ?? null,
    // 保存済みの結果の表示中は、保存できない（現在のデータの条件ではないため）
    loadedRequest: savedView ? null : loaded?.request ?? null,
    // 直近 N 時間の更新では要求本文の時刻が動くが、読み込み条件は同じ。
    loadedConditionsKey: savedView ? null : loaded?.conditionsKey ?? null,
    // 要求の失敗で loaded が消えても、条件を変えたことはこちらで分かる。
    requestedConditionsKey: savedView ? null : requestedConditionsKey,
    loading: showingSaved ? false : loading,
    // 現在の条件に対する応答だけを影響範囲の時点の決定に使う。
    impactTimelineState: showingSaved ? 'ready'
      : !loading && settledLoad?.key === loadKey && settledLoad.outcome !== 'invalid' ? settledLoad.outcome : 'pending',
    // 今の条件に対する結果（成功・失敗・期間や URL の誤り）が出たか。段の始まりを決めるのに使う。
    resultSettled: showingSaved || (!loading && settledLoad?.key === loadKey),
    error: showingSaved ? null : error,
    sortOrder,
    setSortOrder,
    vcenters,
  }
}
