/**
 * 調査の 4 段の状態と「次にすること」を決める（表示だけを決める純粋な関数）。
 *
 * 段の状態は URL にも条件にも入れない。入口と、利用者が済ませた操作から決める。
 */

export type InvestigationStep = 1 | 2 | 3 | 4

export const INVESTIGATION_STEP_NAMES: Record<InvestigationStep, string> = {
  1: '範囲を決める',
  2: '手掛かりを見つける',
  3: '出来事で確かめる',
  4: '記録して共有',
}

/**
 * 画面を開いた経路（4.1）。`saved` は保存結果の表示と、スナップショットの条件での再集計。
 * 起点と対象の両方があるときは `anchor`（13 章の決定 4）。`target` は起点が無く vCenter と moid があるとき。
 */
export type TimelineEntry = 'direct' | 'anchor' | 'target' | 'saved'

/** 済んだ操作の鍵。どれも、利用者がその操作をしたときに入れる。 */
export type InvestigationDoneKey = 'saved' | 'overview' | 'clues' | 'anchor' | 'confirm' | 'impact' | 'record'

export const STEP_OF_DONE_KEY: Record<InvestigationDoneKey, InvestigationStep> = {
  saved: 1,
  overview: 2,
  clues: 2,
  anchor: 3,
  confirm: 3,
  impact: 3,
  record: 4,
}

/** 段の状態。`stale` は「（要確認）」、`done` は「（済み）」、`none` は状態の文字なし。 */
export type InvestigationStepState = 'done' | 'stale' | 'none'

/**
 * 表示中の結果の状態。`none` は結果がまだ無い（読み込み中）。
 * `unresolved` は対象名だけで絞っていて moid が無い（対象が未確定）。
 */
export type InvestigationResult = 'none' | 'failed' | 'invalid' | 'empty' | 'unresolved' | 'ready'

export type InvestigationProgress = {
  readonly done: ReadonlySet<InvestigationDoneKey>
  readonly stale: ReadonlySet<InvestigationStep>
}

/** 入口から始める段（4.2）。結果が失敗・0 件・未確定なら、入口によらず段 1 から始める。 */
export function startStepOf(entry: TimelineEntry, blocked = false): InvestigationStep {
  if (blocked) return 1
  switch (entry) {
    case 'saved': return 1
    case 'anchor':
    case 'target': return 3
    case 'direct': return 2
  }
}

/** 結果が段 1 の操作を求める状態か（失敗・URL の問題・0 件・未確定）。 */
export function isBlockedResult(result: InvestigationResult): boolean {
  return result === 'failed' || result === 'invalid' || result === 'empty' || result === 'unresolved'
}

/** 4 段それぞれの状態（3.3 の表）。 */
export function investigationStepStates(
  { done, stale }: InvestigationProgress,
  { loading, result }: { loading: boolean; result: InvestigationResult },
): Record<InvestigationStep, InvestigationStepState> {
  const state = (step: InvestigationStep, keys: readonly InvestigationDoneKey[]): InvestigationStepState =>
    stale.has(step) ? 'stale' : keys.some((key) => done.has(key)) ? 'done' : 'none'
  return {
    1: loading || result === 'none' ? 'none' : isBlockedResult(result) ? 'stale' : 'done',
    2: state(2, ['overview', 'clues']),
    3: state(3, ['anchor', 'confirm', 'impact']),
    4: state(4, ['record']),
  }
}

/** 次にすることで勧める操作。段の移動ボタンと同じ行き先に移る。 */
export type InvestigationActionId =
  | 'saved' | 'overview' | 'clues' | 'anchor' | 'items' | 'impact' | 'records'
  | 'conditions' | 'widen' | 'pickEntity'

type OrderedAction = 'saved' | 'overview' | 'clues' | 'anchor' | 'items' | 'impact' | 'records'

const ACTION_DEFINITIONS: Record<OrderedAction, { step: InvestigationStep; label: string; doneKey: InvestigationDoneKey }> = {
  saved: { step: 1, label: '保存結果を確かめる', doneKey: 'saved' },
  overview: { step: 2, label: '件数の推移を見る', doneKey: 'overview' },
  clues: { step: 2, label: '手掛かりを見る', doneKey: 'clues' },
  anchor: { step: 3, label: '起点付近へ移動', doneKey: 'anchor' },
  items: { step: 3, label: '出来事の一覧を見る', doneKey: 'confirm' },
  impact: { step: 3, label: '影響範囲と変更を見る', doneKey: 'impact' },
  records: { step: 4, label: '保存と共有へ', doneKey: 'record' },
}

/**
 * 入口ごとの操作の順（4.2 の表）。押せるボタンが無い操作は入れない。
 * - 起点付き: 起点付近へ移動 →（対象があれば）影響範囲と変更を見る → 手掛かりを見る → 件数の推移を見る → 保存と共有へ
 * - 対象を絞る: 影響範囲と変更を見る → 手掛かりを見る → 出来事の一覧を見る → 保存と共有へ
 * - 保存結果: 保存結果を確かめる → 手掛かりを見る → 出来事の一覧を見る → 保存と共有へ
 *   （スナップショットの条件で再集計した入口は保存結果を持たないので、「保存結果を確かめる」を入れない）
 * - 直接開く: 件数の推移を見る → 手掛かりを見る → 出来事の一覧を見る → 保存と共有へ
 *
 * 起点を外した起点付きの入口と、対象を外した対象を絞る入口は、直接開くと同じ順にする（押すボタンが無いため）。
 */
export function entryActionOrder(
  entry: TimelineEntry,
  { hasAnchor, hasTarget, hasSavedResult }: { hasAnchor: boolean; hasTarget: boolean; hasSavedResult: boolean },
): OrderedAction[] {
  if (entry === 'saved') return [...(hasSavedResult ? ['saved' as const] : []), 'clues', 'items', 'records']
  if (entry === 'anchor' && hasAnchor) {
    return ['anchor', ...(hasTarget ? ['impact' as const] : []), 'clues', 'overview', 'records']
  }
  if (entry === 'target' && hasTarget) return ['impact', 'clues', 'items', 'records']
  return ['overview', 'clues', 'items', 'records']
}

/** 対象が未確定のときの候補。`pending` は読み直しの途中か対象の欄を書き換えている途中で、候補をまだ決めていない。 */
export type EntityCandidateState = 'available' | 'none' | 'pending'

export type InvestigationNextAction = {
  /** 勧める段（その段に「（次はここ）」を付ける）。 */
  readonly step: InvestigationStep
  readonly text: string
  /**
   * 塗りのボタン。待つだけのときと、ほかの欄のボタンを使うときは null。
   * 段 3 にいて一覧の行を勧めるときも null にする（戻ったばかりの行から一覧の見出しへフォーカスを移さない）。
   */
  readonly action: { readonly id: InvestigationActionId; readonly label: string } | null
  /** 「次の段へ進む」の行き先。今の段が、これまでに進んだ最も先の段より前のときだけ。 */
  readonly forward: InvestigationStep | null
  /** 「確かめていた行に戻る」を出すか（その行が表示中の一覧にあり、今の画面に見えていないとき。今いる段によらない）。 */
  readonly returnToRow: boolean
}

export type InvestigationNextContext = InvestigationProgress & {
  readonly entry: TimelineEntry
  readonly step: InvestigationStep
  readonly furthest: InvestigationStep
  readonly result: InvestigationResult
  readonly hasAnchor: boolean
  readonly hasTarget: boolean
  /** 保存結果を表示している（スナップショットの条件で再集計しただけのときは false）。 */
  readonly hasSavedResult: boolean
  /** 対象が未確定のときの候補の状態。 */
  readonly entityCandidates: EntityCandidateState
  readonly hasHighlight: boolean
  /** 確かめていた行が表示中の一覧にあり、今の画面（2 列では列の見える範囲）に見えていない。 */
  readonly lastRowOffscreen: boolean
  /**
   * 文に入れる値。表示の形に整えたものを渡す。
   * 件数や最多の時間帯のように「更新」だけで変わる値は入れない（文が替わるたびに読み上げが鳴らないように）。
   */
  readonly labels: {
    readonly anchor?: string | null
    readonly target?: string | null
    readonly entity?: string | null
  }
}

const stepTitle = (step: InvestigationStep) => `「${step} ${INVESTIGATION_STEP_NAMES[step]}」`

function actionText(action: OrderedAction, { labels, hasHighlight }: InvestigationNextContext): string {
  switch (action) {
    case 'saved':
      return '保存した時点の結果を表示しています。保存結果の詳細で、保存した日時・期間・運用メモを確かめます。今のデータで見るときは「現在のデータで再集計」を押します。'
    case 'overview':
      return '件数の推移で、件数が急に増えた時間帯を探します。棒をドラッグすると、その範囲を拡大できます。'
    case 'clues':
      return '「自動で見つけた手掛かり」から気になるものを選び、「一覧の該当行を強調」で出来事の一覧の裏付けの行を確かめます。'
    case 'anchor':
      return `起点${labels.anchor ? ` ${labels.anchor}` : ''} に最も近い行から、前後の出来事を読みます。`
    case 'items':
      return hasHighlight ? '強調した行を開き、内容と前後の出来事を確かめます。' : '一覧の行を開き、内容と前後の出来事を確かめます。'
    case 'impact':
      return `${labels.target ? `${labels.target} の` : '絞った対象の'}影響範囲と、直前の構成変更・構成の差分を確かめます。`
    case 'records':
      return '確かめた出来事をインシデントに追加し、調査資料やスナップショットで共有します。'
  }
}

/** 次にすること（3.5）。上から順に当てはめ、最初に当たったものを勧める。 */
export function investigationNextAction(context: InvestigationNextContext): InvestigationNextAction {
  const { step, furthest, done, stale, result, labels } = context
  const extra = (next: Omit<InvestigationNextAction, 'forward' | 'returnToRow'>): InvestigationNextAction => ({
    ...next,
    forward: step < furthest && step < 4 ? ((step + 1) as InvestigationStep) : null,
    returnToRow: context.lastRowOffscreen,
  })

  // 1. 読み込みの失敗・0 件・対象が未確定のときは、入口によらず段 1 の操作。
  switch (result) {
    case 'none':
      return extra({ step: 1, text: '結果が出ると、次にすることをここに示します。', action: null })
    case 'invalid':
      return extra({
        step: 1,
        text: '調査条件に誤りがあるため読み込めませんでした。調査条件を見直して読み込み直します。',
        action: { id: 'conditions', label: '調査条件を見直す' },
      })
    case 'failed':
      return extra({
        step: 1,
        text: '結果を読み込めませんでした。時間をおいて、状態の知らせの「再読み込み」で読み込み直します。',
        action: null,
      })
    case 'unresolved':
      if (context.entityCandidates === 'pending') {
        return extra({
          step: 1,
          text: `対象「${labels.entity ?? ''}」は名前の部分一致で絞っていて、1 つに決まっていません。読み込みが終わると、調査条件の下に対象の候補を出します。`,
          action: null,
        })
      }
      return extra(context.entityCandidates === 'available' ? {
        step: 1,
        text: `対象「${labels.entity ?? ''}」は名前の部分一致で絞っていて、1 つに決まっていません。調査条件の下の候補から対象を決めると、影響範囲と変更を確かめられます。`,
        action: { id: 'pickEntity', label: '対象を選ぶ' },
      } : {
        step: 1,
        text: `対象「${labels.entity ?? ''}」に一致する対象が、この期間の出来事にありません。名前を見直すか、期間を広げてください。`,
        action: { id: 'pickEntity', label: '対象を見直す' },
      })
    case 'empty':
      return extra({
        step: 1,
        text: 'この期間に出来事はありません。期間を広げて読み直します。',
        action: { id: 'widen', label: '期間を広げる' },
      })
    case 'ready':
      break
  }

  const isDone = (action: OrderedAction) => {
    const { step: actionStep, doneKey } = ACTION_DEFINITIONS[action]
    return done.has(doneKey) && !stale.has(actionStep)
  }
  const order = entryActionOrder(context.entry, context)
  const undone = order.filter((action) => !isDone(action))
  // 2. 要確認の段があるときは、その中で最も前の段の操作（done が残っていても勧める）。
  //    入口の順で段が前後しても（起点付きは段 3 から始まる）、段の番号の小さい方を先にする。同じ段の中は入口の順。
  const staleSteps = order.filter((action) => stale.has(ACTION_DEFINITIONS[action].step))
    .sort((a, b) => ACTION_DEFINITIONS[a].step - ACTION_DEFINITIONS[b].step)
  // 3. 今の段に残りがあればそれ、なければ先の段、それもなければ前の段の残り。
  const primary = staleSteps[0]
    ?? undone.find((action) => ACTION_DEFINITIONS[action].step === step)
    ?? undone.find((action) => ACTION_DEFINITIONS[action].step > step)
    ?? undone[0]
  // 4. 残りがなければ「保存と共有へ」。
  if (!primary) {
    return extra({
      step: 4,
      text: 'ひととおり確かめました。引き継ぐときは、スナップショットを保存するか調査資料を出力して渡します。',
      action: { id: 'records', label: ACTION_DEFINITIONS.records.label },
    })
  }

  const definition = ACTION_DEFINITIONS[primary]
  const staleNote = stale.has(definition.step) ? '条件を変えたため、この段の結果が前と変わっています。' : ''
  const body = staleNote + actionText(primary, context)
  let text: string
  if (definition.step === step) {
    text = body
  } else if (definition.step > step) {
    const lead = step === 1
      ? '条件は読み込めています。'
      : `${stepTitle(step)}で見るものは見ました。`
    text = `${lead}次は${stepTitle(definition.step)}です。${body}`
  } else {
    text = `${stepTitle(definition.step)}に戻って確かめます。${body}`
  }
  const action = primary === 'items' && step === 3 ? null : { id: primary, label: definition.label }
  return extra({ step: definition.step, text, action })
}

/**
 * 調査の跡（6.2）。強調と開いた行は、表示中の一覧と照らし合わせて数えた値を渡す
 * （一覧にない行まで数えると、跡があるという判定がずっと真になる）。
 */
export type InvestigationTrace = {
  /** 表示中の一覧で強調している行の数。 */
  readonly highlightedRows: number
  /** 表示中の一覧で開いている行の数。 */
  readonly expandedRows: number
  readonly zoomed: boolean
  readonly alarmSelected: boolean
  /** 今の世代（最後に条件を確定したあと）に済ませた操作（利用者の決定 A）。 */
  readonly recentDone: ReadonlySet<InvestigationDoneKey>
}

/** 調査の跡があるか。条件を確定したときに要確認を付けるか、「この対象で絞る」を下書きに入れるかを決める。 */
export function hasInvestigationTrace(trace: InvestigationTrace): boolean {
  return trace.highlightedRows > 0 || trace.expandedRows > 0 || trace.zoomed || trace.alarmSelected
    || [...trace.recentDone].some((key) => STEP_OF_DONE_KEY[key] >= 2)
}

/**
 * 条件を確定したとき（と保存結果から外れたとき）に要確認にする段（6.3）。跡が無ければ付けない。
 * 段 2・3 は跡があれば付け、段 4 は今の世代に記録・共有が済んでいたときだけ付ける（利用者の決定 A）。
 */
export function staleStepsOnCommit(trace: InvestigationTrace): ReadonlySet<InvestigationStep> {
  if (!hasInvestigationTrace(trace)) return new Set()
  return new Set<InvestigationStep>(trace.recentDone.has('record') ? [2, 3, 4] : [2, 3])
}

/** 下書きの知らせに添える文（6.2）。調査の跡があるときだけ出す。 */
export function draftTraceNotice(
  trace: Pick<InvestigationTrace, 'highlightedRows' | 'expandedRows'>,
  steps: ReadonlySet<InvestigationStep>,
): string {
  // 拡大は下書きの期間で外れ、手掛かりを探すアラームは条件が変わると外れる（6.5）ので、残すものに数えない。
  return `読み込むと、2〜4 の段の結果（件数の推移・手掛かり・出来事の一覧）が変わり、${[...steps].sort().join('・')} の段を「（要確認）」にします。今の調査の跡（強調 ${trace.highlightedRows} 行・開いた行 ${trace.expandedRows} 件）は消しません。`
}

/** 要確認の理由の文（6.3・4.3）。見出しの 4 行目の「詳しく」に入れる。要確認の段が無ければ null。 */
export function staleNoticeText(
  stale: ReadonlySet<InvestigationStep>,
  reason: 'conditions' | 'saved' | null,
): string | null {
  if (stale.size === 0) return null
  const steps = [...stale].sort().join('・')
  const cause = reason === 'saved' ? '保存結果から現在のデータに替えた' : '条件を変えて読み直した'
  return `${cause}ため、${steps} の段の結果は前と変わっています。強調・開いた行・手掛かりのタブはそのまま残しています。`
}

/** 状態の行に 1 行で畳んで出す、要確認の短い文（5.3・利用者の決定 B）。 */
export function staleShortText(stale: ReadonlySet<InvestigationStep>): string | null {
  if (stale.size === 0) return null
  return `${[...stale].sort().join('・')} の段は要確認です。`
}
