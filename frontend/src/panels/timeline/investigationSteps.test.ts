import { describe, expect, it } from 'vitest'

import {
  draftTraceNotice,
  entryActionOrder,
  hasInvestigationTrace,
  staleNoticeText,
  staleShortText,
  staleStepsOnCommit,
  investigationNextAction,
  investigationStepStates,
  startStepOf,
  type InvestigationDoneKey,
  type InvestigationNextContext,
  type InvestigationStep,
} from './investigationSteps'
import { investigationStepsReducer } from './useInvestigationSteps'

const context = (overrides: Partial<InvestigationNextContext> = {}): InvestigationNextContext => ({
  entry: 'direct',
  step: 2,
  furthest: 2,
  done: new Set(),
  stale: new Set(),
  result: 'ready',
  hasAnchor: false,
  hasTarget: false,
  hasSavedResult: false,
  entityCandidates: 'available',
  hasHighlight: false,
  lastRowOffscreen: false,
  labels: { anchor: '2026/03/22 0:30:00', target: 'vm-a' },
  ...overrides,
})
const done = (...keys: InvestigationDoneKey[]) => new Set(keys)

describe('startStepOf', () => {
  it('直接開くは段 2、起点付きと対象を絞るは段 3、保存結果は段 1 から始め、失敗・0 件・未確定なら段 1 から始める', () => {
    expect(startStepOf('direct')).toBe(2)
    expect(startStepOf('anchor')).toBe(3)
    expect(startStepOf('target')).toBe(3)
    expect(startStepOf('saved')).toBe(1)
    for (const entry of ['direct', 'anchor', 'target', 'saved'] as const) expect(startStepOf(entry, true)).toBe(1)
  })
})

describe('investigationStepStates', () => {
  const states = (keys: InvestigationDoneKey[], result: InvestigationNextContext['result'] = 'ready', loading = false, stale: InvestigationStep[] = []) =>
    investigationStepStates({ done: new Set(keys), stale: new Set(stale) }, { loading, result })

  it('段 1 は読み込めたら済み、読み込み中は状態なし、失敗・URL の問題・0 件・未確定は要確認', () => {
    expect(states([])[1]).toBe('done')
    expect(states([], 'ready', true)[1]).toBe('none')
    expect(states([], 'none')[1]).toBe('none')
    for (const result of ['failed', 'invalid', 'empty', 'unresolved'] as const) {
      expect(states([], result)[1]).toBe('stale')
    }
  })

  it('段 2〜4 は対応する操作が済むと済みになる', () => {
    expect(states([])).toMatchObject({ 2: 'none', 3: 'none', 4: 'none' })
    expect(states(['overview'])[2]).toBe('done')
    expect(states(['clues'])[2]).toBe('done')
    for (const key of ['anchor', 'confirm', 'impact'] as const) expect(states([key])[3]).toBe('done')
    expect(states(['record'])[4]).toBe('done')
    // 保存結果を確かめた鍵は段 1 のもので、段 2〜4 を済みにしない。
    expect(states(['saved'])).toMatchObject({ 2: 'none', 3: 'none', 4: 'none' })
  })

  it('要確認の段は、操作が済んでいても要確認にする', () => {
    expect(states(['overview', 'confirm'], 'ready', false, [2, 3])).toMatchObject({ 2: 'stale', 3: 'stale' })
  })
})

describe('entryActionOrder', () => {
  it('直接開くは件数の推移 → 手掛かり → 一覧 → 保存と共有', () => {
    expect(entryActionOrder('direct', { hasAnchor: false, hasTarget: true, hasSavedResult: false })).toEqual(['overview', 'clues', 'items', 'records'])
  })

  it('起点付きは起点付近から始め、対象があれば影響範囲と変更を 2 番目に差し込む', () => {
    expect(entryActionOrder('anchor', { hasAnchor: true, hasTarget: false, hasSavedResult: false })).toEqual(['anchor', 'clues', 'overview', 'records'])
    expect(entryActionOrder('anchor', { hasAnchor: true, hasTarget: true, hasSavedResult: false })).toEqual(['anchor', 'impact', 'clues', 'overview', 'records'])
  })

  it('対象を絞るは影響範囲と変更から始め、対象を外すと直接開くと同じ順にする', () => {
    const flags = { hasAnchor: false, hasTarget: true, hasSavedResult: false }
    expect(entryActionOrder('target', flags)).toEqual(['impact', 'clues', 'items', 'records'])
    expect(entryActionOrder('target', { ...flags, hasTarget: false })).toEqual(['overview', 'clues', 'items', 'records'])
  })

  it('保存結果は「保存結果を確かめる」から始め、保存結果を持たない再集計の入口では出さない（起点や対象があっても）', () => {
    const flags = { hasAnchor: true, hasTarget: true, hasSavedResult: true }
    expect(entryActionOrder('saved', flags)).toEqual(['saved', 'clues', 'items', 'records'])
    expect(entryActionOrder('saved', { ...flags, hasSavedResult: false })).toEqual(['clues', 'items', 'records'])
  })

  it('起点を外した起点付きの入口では、ボタンの無い「起点付近へ移動」を勧めない', () => {
    expect(entryActionOrder('anchor', { hasAnchor: false, hasTarget: true, hasSavedResult: false })).toEqual(['overview', 'clues', 'items', 'records'])
  })
})

describe('investigationNextAction', () => {
  it('直接開いた直後は、段 2 の「件数の推移を見る」を勧める（「更新」で変わる件数や最多の時間帯は文に入れない）', () => {
    const next = investigationNextAction(context())
    expect(next).toMatchObject({ step: 2, action: { id: 'overview', label: '件数の推移を見る' }, forward: null, returnToRow: false })
    expect(next.text).toBe('件数の推移で、件数が急に増えた時間帯を探します。棒をドラッグすると、その範囲を拡大できます。')
  })

  it('入口ごとの順に、まだ済んでいない操作を拾う', () => {
    expect(investigationNextAction(context({ done: done('overview') })).action?.id).toBe('clues')
    const anchored = context({ entry: 'anchor', step: 3, furthest: 3, hasAnchor: true, hasTarget: true })
    expect(investigationNextAction(anchored).action?.id).toBe('anchor')
    expect(investigationNextAction({ ...anchored, done: done('anchor') }).action?.id).toBe('impact')
  })

  it('起点と対象の両方がある入口（起点付き）では、起点付近の次に影響範囲と変更を勧める', () => {
    const both = context({ entry: 'anchor', step: 3, furthest: 3, hasAnchor: true, hasTarget: true })
    expect(investigationNextAction(both)).toMatchObject({ step: 3, action: { id: 'anchor', label: '起点付近へ移動' } })
    const next = investigationNextAction({ ...both, done: done('anchor') })
    expect(next).toMatchObject({ step: 3, action: { id: 'impact', label: '影響範囲と変更を見る' } })
    expect(next.text).toBe('vm-a の影響範囲と、直前の構成変更・構成の差分を確かめます。')
  })

  it('対象を絞る入口では、段 3 の「影響範囲と変更を見る」から勧め、済んだら段 2 の手掛かりへ', () => {
    const target = context({ entry: 'target', step: 3, furthest: 3, hasTarget: true })
    expect(investigationNextAction(target)).toMatchObject({ step: 3, action: { id: 'impact' } })
    const next = investigationNextAction({ ...target, done: done('impact') })
    // 今の段（3）の残りは一覧の行を開くこと。段 3 では塗りのボタンを出さない。
    expect(next).toMatchObject({ step: 3, action: null })
    expect(investigationNextAction({ ...target, done: done('impact', 'confirm') })).toMatchObject({ step: 4, action: { id: 'records' } })
  })

  it('保存結果の入口では、段 1 の「保存結果を確かめる」を先頭に勧め、済んだら段 2 の手掛かりへ', () => {
    const saved = context({ entry: 'saved', step: 1, furthest: 1, hasSavedResult: true })
    const first = investigationNextAction(saved)
    expect(first).toMatchObject({ step: 1, action: { id: 'saved', label: '保存結果を確かめる' } })
    expect(first.text).toMatch(/^保存した時点の結果を表示しています。/)
    const next = investigationNextAction({ ...saved, done: done('saved') })
    expect(next).toMatchObject({ step: 2, action: { id: 'clues' } })
    expect(next.text).toMatch(/^条件は読み込めています。次は「2 手掛かりを見つける」です。/)
    // スナップショットの条件で再集計した入口（保存結果なし）では、「保存結果を確かめる」を勧めない。
    expect(investigationNextAction({ ...saved, hasSavedResult: false })).toMatchObject({ step: 2, action: { id: 'clues' } })
  })

  it('保存結果から外れたとき（入口が直接開く・起点付きに移ったとき）は「保存結果を確かめる」を勧めず、済んだ操作を引き継ぐ', () => {
    const left = context({ entry: 'direct', step: 1, furthest: 2, hasSavedResult: false, done: done('clues') })
    const next = investigationNextAction(left)
    expect(next.action?.id).toBe('overview')
    const anchored = investigationNextAction({ ...left, entry: 'anchor', hasAnchor: true })
    expect(anchored.action?.id).toBe('anchor')
  })

  it('今の段に残りがあればそれ、なければ先の段、それもなければ前の段の残りを勧め、文を書き分ける', () => {
    // 今の段（2）の残り
    const same = investigationNextAction(context({ done: done('overview') }))
    expect(same).toMatchObject({ step: 2, action: { id: 'clues' } })
    expect(same.text).toMatch(/^「自動で見つけた手掛かり」から/)
    // 先の段
    const ahead = investigationNextAction(context({ done: done('overview', 'clues') }))
    expect(ahead).toMatchObject({ step: 3, action: { id: 'items' } })
    expect(ahead.text).toMatch(/^「2 手掛かりを見つける」で見るものは見ました。次は「3 出来事で確かめる」です。一覧の行を開き/)
    // 段 1 からは、読み込めた件数を添えて先の段を勧める
    expect(investigationNextAction(context({ step: 1 })).text).toMatch(/^条件は読み込めています。次は「2 手掛かりを見つける」です。/)
    // 前の段
    const back = investigationNextAction(context({ step: 4, furthest: 4, done: done('record', 'confirm') }))
    expect(back).toMatchObject({ step: 2, action: { id: 'overview' } })
    expect(back.text).toMatch(/^「2 手掛かりを見つける」に戻って確かめます。件数の推移で/)
  })

  it('強調した行があるときは、一覧の操作の文を強調した行に合わせる', () => {
    const next = investigationNextAction(context({ step: 3, furthest: 3, done: done('overview', 'clues'), hasHighlight: true }))
    expect(next.text).toBe('強調した行を開き、内容と前後の出来事を確かめます。')
  })

  it('段 3 にいて一覧の行を勧めるときは、「出来事の一覧を見る」を塗りのボタンで出さない', () => {
    const inStep = investigationNextAction(context({ step: 3, furthest: 3, done: done('overview', 'clues') }))
    expect(inStep).toMatchObject({ step: 3, action: null })
    expect(inStep.text).toBe('一覧の行を開き、内容と前後の出来事を確かめます。')
    // ほかの段からは、段 3 へ移るボタンとして出す。
    expect(investigationNextAction(context({ step: 2, done: done('overview', 'clues') })).action).toEqual({ id: 'items', label: '出来事の一覧を見る' })
  })

  it('残りがなければ「保存と共有へ」', () => {
    const next = investigationNextAction(context({ step: 4, furthest: 4, done: done('overview', 'clues', 'confirm', 'record') }))
    expect(next).toMatchObject({ step: 4, action: { id: 'records', label: '保存と共有へ' } })
    expect(next.text).toMatch(/^ひととおり確かめました。/)
  })

  it('起点付きの入口でも、要確認の段のうち最も前の段（段 2）の操作を先に勧める', () => {
    const next = investigationNextAction(context({
      entry: 'anchor', step: 3, furthest: 3, hasAnchor: true, done: done('anchor', 'clues'), stale: new Set([2, 3, 4]),
    }))
    expect(next).toMatchObject({ step: 2, action: { id: 'clues' } })
  })

  it('要確認の段は、操作が済んでいても先に勧め、条件を変えたことを添える', () => {
    const next = investigationNextAction(context({ step: 4, furthest: 4, done: done('overview', 'clues', 'confirm', 'record'), stale: new Set([3, 4]) }))
    expect(next).toMatchObject({ step: 3, action: { id: 'items' } })
    expect(next.text).toMatch(/条件を変えたため、この段の結果が前と変わっています。一覧の行を開き/)
  })

  it.each([
    ['failed', null, /^結果を読み込めませんでした。/],
    ['invalid', { id: 'conditions', label: '調査条件を見直す' }, /^調査条件に誤りがあるため/],
    ['empty', { id: 'widen', label: '期間を広げる' }, /^この期間に出来事はありません。/],
    ['unresolved', { id: 'pickEntity', label: '対象を選ぶ' }, /^対象「vm」は名前の部分一致で絞っていて/],
    ['none', null, /^結果が出ると、次にすることをここに示します。/],
  ] as const)('結果が %s のときは、入口によらず段 1 の操作を勧める', (result, action, text) => {
    for (const entry of ['direct', 'anchor', 'target', 'saved'] as const) {
      const next = investigationNextAction(context({ entry, step: 3, furthest: 3, result, hasAnchor: true, labels: { entity: 'vm' } }))
      expect(next.step).toBe(1)
      expect(next.action).toEqual(action)
      expect(next.text).toMatch(text)
    }
  })

  it('対象が未確定で候補が無いときは、名前を見直すか期間を広げることを勧める', () => {
    const next = investigationNextAction(context({ result: 'unresolved', entityCandidates: 'none', labels: { entity: 'vm' } }))
    expect(next).toMatchObject({ step: 1, action: { id: 'pickEntity', label: '対象を見直す' } })
    expect(next.text).toBe('対象「vm」に一致する対象が、この期間の出来事にありません。名前を見直すか、期間を広げてください。')
  })

  it('対象が未確定で、読み直しの途中や対象の欄を書き換えている途中（候補が決まっていない）は、候補を勧めずに待つ', () => {
    const next = investigationNextAction(context({ result: 'unresolved', entityCandidates: 'pending', labels: { entity: 'vm' } }))
    expect(next).toMatchObject({ step: 1, action: null })
    expect(next.text).toBe('対象「vm」は名前の部分一致で絞っていて、1 つに決まっていません。読み込みが終わると、調査条件の下に対象の候補を出します。')
  })

  it('今の段が進んだ最も先の段より前のときだけ「次の段へ進む」を出す', () => {
    expect(investigationNextAction(context({ step: 1, furthest: 3 })).forward).toBe(2)
    expect(investigationNextAction(context({ step: 3, furthest: 3 })).forward).toBeNull()
    expect(investigationNextAction(context({ step: 2, furthest: 4, result: 'failed' })).forward).toBe(3)
  })

  it('確かめていた行が今の画面に見えていないときだけ「確かめていた行に戻る」を出す（今いる段によらない）', () => {
    expect(investigationNextAction(context({ step: 2, lastRowOffscreen: true })).returnToRow).toBe(true)
    expect(investigationNextAction(context({ step: 3, furthest: 3, lastRowOffscreen: true })).returnToRow).toBe(true)
    expect(investigationNextAction(context({ step: 2, lastRowOffscreen: false })).returnToRow).toBe(false)
    expect(investigationNextAction(context({ step: 3, furthest: 3, lastRowOffscreen: false })).returnToRow).toBe(false)
  })
})

describe('調査の跡と要確認の文（G2）', () => {
  const trace = { highlightedRows: 0, expandedRows: 0, zoomed: false, alarmSelected: false, recentDone: new Set<InvestigationDoneKey>() }

  it('強調・開いた行（表示中の一覧で数えた数）・拡大・アラームの選択・段 2〜4 の済んだ操作のどれかがあれば、跡がある', () => {
    expect(hasInvestigationTrace(trace)).toBe(false)
    expect(hasInvestigationTrace({ ...trace, highlightedRows: 1 })).toBe(true)
    expect(hasInvestigationTrace({ ...trace, expandedRows: 1 })).toBe(true)
    expect(hasInvestigationTrace({ ...trace, zoomed: true })).toBe(true)
    expect(hasInvestigationTrace({ ...trace, alarmSelected: true })).toBe(true)
    expect(hasInvestigationTrace({ ...trace, recentDone: done('clues') })).toBe(true)
    // 段 1 の「保存結果を確かめる」だけでは、後の段の跡ではない。
    expect(hasInvestigationTrace({ ...trace, recentDone: done('saved') })).toBe(false)
  })

  it('確定で要確認にする段: 跡が無ければ無し、あれば 2・3、今の世代に記録・共有が済んでいれば 4 も（決定 A）', () => {
    expect([...staleStepsOnCommit(trace)]).toEqual([])
    expect([...staleStepsOnCommit({ ...trace, expandedRows: 1 })].sort()).toEqual([2, 3])
    expect([...staleStepsOnCommit({ ...trace, recentDone: done('record') })].sort()).toEqual([2, 3, 4])
  })

  it('下書きの知らせには、要確認にする段と、残す強調と開いた行の数を書く', () => {
    expect(draftTraceNotice({ highlightedRows: 3, expandedRows: 1 }, new Set([3, 2]))).toBe(
      '読み込むと、2〜4 の段の結果（件数の推移・手掛かり・出来事の一覧）が変わり、2・3 の段を「（要確認）」にします。今の調査の跡（強調 3 行・開いた行 1 件）は消しません。',
    )
  })

  it('状態の行に出す要確認の短い文は、段の番号を並べる', () => {
    expect(staleShortText(new Set([4, 2, 3]))).toBe('2・3・4 の段は要確認です。')
    expect(staleShortText(new Set())).toBeNull()
  })

  it('要確認の理由の文は、残っている要確認の段と理由で書き分け、段が無ければ出さない', () => {
    expect(staleNoticeText(new Set([4, 2, 3]), 'conditions')).toBe(
      '条件を変えて読み直したため、2・3・4 の段の結果は前と変わっています。強調・開いた行・手掛かりのタブはそのまま残しています。',
    )
    expect(staleNoticeText(new Set([3]), 'saved')).toMatch(/^保存結果から現在のデータに替えたため、3 の段の結果/)
    expect(staleNoticeText(new Set(), 'conditions')).toBeNull()
  })
})

describe('investigationStepsReducer', () => {
  const started = (conditionsKey: string | null) => investigationStepsReducer(
    investigationStepsReducer({ epoch: 0 } as never, { type: 'reset', entry: 'direct', entryNonce: 1, conditionsKey }),
    { type: 'done', key: 'confirm' },
  )

  it('条件を変えて読み直しても、済んだ操作を空にしない（要確認は commit で付ける、6.3）', () => {
    const state = investigationStepsReducer(started('a'), { type: 'conditionsChanged', conditionsKey: 'b' })
    expect([...state.done]).toEqual(['confirm'])
    expect([...state.stale]).toEqual([])
  })

  it('保存結果から外れたとき（鍵が無い状態から替わったとき）は、済んだ操作を保つ', () => {
    const state = investigationStepsReducer(started(null), { type: 'conditionsChanged', conditionsKey: 'b' })
    expect([...state.done]).toEqual(['confirm'])
  })

  const commit = (state: ReturnType<typeof started>, reason: 'conditions' | 'saved', steps: InvestigationStep[] = [2, 3, 4]) =>
    investigationStepsReducer(state, { type: 'commit', reason, steps: new Set(steps) })

  it('要確認を付けると指定の段を要確認にし、その段の操作で外す。理由は最後の段が外れるまで保つ', () => {
    const stale = commit(started('a'), 'conditions')
    expect([...stale.stale].sort()).toEqual([2, 3, 4])
    expect(stale.staleReason).toBe('conditions')
    const confirmed = investigationStepsReducer(stale, { type: 'done', key: 'confirm' })
    expect([...confirmed.stale].sort()).toEqual([2, 4])
    expect(confirmed.staleReason).toBe('conditions')
    const cleared = [{ type: 'done', key: 'clues' }, { type: 'done', key: 'record' }].reduce(
      (state, action) => investigationStepsReducer(state, action as never), confirmed)
    expect([...cleared.stale]).toEqual([])
    expect(cleared.staleReason).toBeNull()
  })

  it('要確認を付けると世代を替え、確定より前に始めた書き出しが段 4 の要確認を外さない', () => {
    const opened = started('a')
    const stale = commit(opened, 'conditions')
    expect(stale.epoch).not.toBe(opened.epoch)
    const late = investigationStepsReducer(stale, { type: 'done', key: 'record', epoch: opened.epoch })
    expect(late.stale.has(4)).toBe(true)
    expect(late.done.has('record')).toBe(false)
  })

  it('入口から作り直すと要確認も消す', () => {
    const stale = commit(started('a'), 'saved')
    const reset = investigationStepsReducer(stale, { type: 'reset', entry: 'direct', entryNonce: 2, conditionsKey: 'b' })
    expect([...reset.stale]).toEqual([])
    expect(reset.staleReason).toBeNull()
  })

  it('確定すると今の世代の済みを空にする（済んだ操作の集合は保つ）。跡が無いときは要確認も世代の番号も替えない', () => {
    const opened = started('a')
    expect([...opened.recentDone]).toEqual(['confirm'])
    const committed = commit(opened, 'conditions', [2, 3])
    expect([...committed.recentDone]).toEqual([])
    expect([...committed.done]).toEqual(['confirm'])
    expect([...committed.stale].sort()).toEqual([2, 3])
    const again = investigationStepsReducer(committed, { type: 'done', key: 'confirm' })
    expect([...again.recentDone]).toEqual(['confirm'])
    const quiet = commit(opened, 'saved', [])
    expect([...quiet.recentDone]).toEqual([])
    expect([...quiet.stale]).toEqual([])
    expect(quiet.epoch).toBe(opened.epoch)
  })

  it('要確認を付けたあとにも、前から残る要確認の段は保つ', () => {
    const first = commit(started('a'), 'conditions', [2, 3, 4])
    const second = commit(first, 'saved', [2, 3])
    expect([...second.stale].sort()).toEqual([2, 3, 4])
  })

  it('条件が変わると世代が替わり、古い世代での済みは入れない。保存結果から外れたときは世代を保つ', () => {
    const opened = started('a')
    const record = (state: ReturnType<typeof started>, epoch: number) =>
      investigationStepsReducer(state, { type: 'done', key: 'record', epoch })
    expect(record(opened, opened.epoch).done.has('record')).toBe(true)
    const changed = investigationStepsReducer(opened, { type: 'conditionsChanged', conditionsKey: 'b' })
    expect(changed.epoch).not.toBe(opened.epoch)
    expect(record(changed, opened.epoch).done.has('record')).toBe(false)
    expect(record(changed, changed.epoch).done.has('record')).toBe(true)
    const reset = investigationStepsReducer(changed, { type: 'reset', entry: 'direct', entryNonce: 2, conditionsKey: 'b' })
    expect(reset.epoch).not.toBe(changed.epoch)
    expect(record(reset, changed.epoch).done.has('record')).toBe(false)
    // 保存結果（鍵が無い）から外れたときは済んだ操作を保つので、世代も替えない。
    const fromSaved = started(null)
    const left = investigationStepsReducer(fromSaved, { type: 'conditionsChanged', conditionsKey: 'b' })
    expect(left.epoch).toBe(fromSaved.epoch)
    expect(record(left, fromSaved.epoch).done.has('record')).toBe(true)
  })

  it('別の段へ移ったときだけ移った回数を増やし、入口が替わったら 0 に戻す', () => {
    const go = (state: ReturnType<typeof started>, step: 1 | 2 | 3 | 4) => investigationStepsReducer(state, { type: 'go', step })
    const opened = started('a')
    expect(opened.step).toBe(2)
    expect(opened.moves).toBe(0)
    // 今いる段への移動では増やさない。
    expect(go(opened, 2).moves).toBe(0)
    const third = go(opened, 3)
    expect(third.moves).toBe(1)
    expect(go(third, 3).moves).toBe(1)
    const first = go(third, 1)
    expect(first.moves).toBe(2)
    const reset = investigationStepsReducer(first, { type: 'reset', entry: 'anchor', entryNonce: 2, conditionsKey: 'a' })
    expect(reset.moves).toBe(0)
  })
})
