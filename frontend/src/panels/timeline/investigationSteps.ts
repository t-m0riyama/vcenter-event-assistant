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

/** 画面を開いた経路。F1b では「直接開く」と「起点付き」だけを扱い、残りは「直接開く」と同じに扱う。 */
export type TimelineEntry = 'direct' | 'anchor'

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

/** 入口から始める段。結果が失敗・0 件・未確定なら、入口によらず段 1 から始める。 */
export function startStepOf(entry: TimelineEntry, blocked = false): InvestigationStep {
  if (blocked) return 1
  return entry === 'anchor' ? 3 : 2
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
  | 'overview' | 'clues' | 'anchor' | 'items' | 'impact' | 'records'
  | 'conditions' | 'widen' | 'pickEntity'

type OrderedAction = 'overview' | 'clues' | 'anchor' | 'items' | 'impact' | 'records'

const ACTION_DEFINITIONS: Record<OrderedAction, { step: InvestigationStep; label: string; doneKey: InvestigationDoneKey }> = {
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
 * - 直接開く: 件数の推移を見る → 手掛かりを見る → 出来事の一覧を見る → 保存と共有へ
 *
 * 起点を外した起点付きの入口は、直接開くと同じ順にする（「起点付近へ移動」のボタンが無いため）。
 */
export function entryActionOrder(
  entry: TimelineEntry,
  { hasAnchor, hasTarget }: { hasAnchor: boolean; hasTarget: boolean },
): OrderedAction[] {
  if (entry === 'anchor' && hasAnchor) {
    return ['anchor', ...(hasTarget ? ['impact' as const] : []), 'clues', 'overview', 'records']
  }
  return ['overview', 'clues', 'items', 'records']
}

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
      return extra({
        step: 1,
        text: `対象「${labels.entity ?? ''}」は名前の部分一致で絞っていて、1 つに決まっていません。調査条件の対象を見直すか、一覧の行を開いて「この対象で絞る」を押すと、影響範囲と変更を確かめられます。`,
        action: { id: 'pickEntity', label: '対象を選ぶ' },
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
  const staleSteps = order.filter((action) => stale.has(ACTION_DEFINITIONS[action].step))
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
