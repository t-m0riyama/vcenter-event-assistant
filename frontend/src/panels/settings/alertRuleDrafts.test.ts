import { describe, expect, it } from 'vitest'
import {
  applyAlertRuleEdit,
  discardAlertRuleDraft,
  draftKey,
  draftValues,
  markAlertRuleDraftConflict,
  reconcileAlertRuleDrafts,
  type AlertRuleDraftSource,
  type AlertRuleDrafts,
} from './alertRuleDrafts'

const initialRevision = '81d535f3-9d2b-4050-a276-284566833a48'
const recentRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'

const rule = (patch: Partial<AlertRuleDraftSource> = {}): AlertRuleDraftSource => ({
  id: 7,
  created_at: '2026-10-01T00:00:00Z',
  revision: initialRevision,
  name: 'High score',
  rule_type: 'event_score',
  alert_level: 'critical',
  is_enabled: true,
  config: { threshold: 80, cooldown_minutes: 30 },
  ...patch,
})

const key = draftKey(rule())

describe('alertRuleDrafts', () => {
  it('変えた項目だけを持ち、元の値に戻したら外し、何も残らなければ下書きごと捨てる', () => {
    let drafts: AlertRuleDrafts = {}
    drafts = applyAlertRuleEdit(drafts, rule(), { alert_level: 'warning' })
    expect(drafts[key].edits).toEqual({ alert_level: 'warning' })
    drafts = applyAlertRuleEdit(drafts, rule(), { name: 'Renamed' })
    expect(drafts[key].edits).toEqual({ alert_level: 'warning', name: 'Renamed' })
    drafts = applyAlertRuleEdit(drafts, rule(), { alert_level: 'critical' })
    expect(drafts[key].edits).toEqual({ name: 'Renamed' })
    drafts = applyAlertRuleEdit(drafts, rule(), { name: 'High score' })
    expect(drafts).toEqual({})
  })

  it('編集欄にはサーバの値に変えた項目だけを重ねて出す', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    const reloaded = rule({ alert_level: 'error' })
    expect(draftValues(reloaded, drafts[key])).toMatchObject({ name: 'Renamed', alert_level: 'error' })
  })

  it('読み直しで変化が無ければ同じオブジェクトを返す', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    expect(reconcileAlertRuleDrafts(drafts, [rule()])).toBe(drafts)
  })

  it('編集欄の値が同じでも読み直した版を保存に使う', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    const next = reconcileAlertRuleDrafts(drafts, [rule({ revision: recentRevision })])
    expect(next[key]).toMatchObject({ baseRevision: recentRevision, edits: { name: 'Renamed' }, conflict: false })
  })

  it('インポートでルールの種別が変わったら、別の項目を編集していた場合も競合にする', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    const next = reconcileAlertRuleDrafts(drafts, [rule({ rule_type: 'metric_threshold', revision: recentRevision })])
    expect(next[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: true })
  })

  it('保存で競合したら、別の操作で一覧が更新されても下書きを保持する', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    const conflicted = markAlertRuleDraftConflict(drafts, rule())
    const next = reconcileAlertRuleDrafts(conflicted, [rule({ name: 'Renamed', revision: recentRevision })])
    expect(next[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: true })
  })

  it('触っていない項目がサーバで変わっても競合にせず、base を読み直した値にする', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    const next = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error', is_enabled: false })])
    expect(next[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: false })
    expect(next[key].base).toMatchObject({ alert_level: 'error', is_enabled: false })
  })

  it('変えた項目がサーバで別の値に変わったら競合にし、捨てるまで印を残す', () => {
    let drafts = applyAlertRuleEdit({}, rule(), { alert_level: 'warning' })
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error' })])
    expect(drafts[key]).toMatchObject({ edits: { alert_level: 'warning' }, conflict: true })
    // 次の読み直しで変化が無くても印は消えない
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error' })])
    expect(drafts[key].conflict).toBe(true)
    expect(discardAlertRuleDraft(drafts, rule())).toEqual({})
  })

  it('利用者の値とサーバの値が同じになった項目は外し、その後サーバが変わっても重ねない', () => {
    // A（critical）→ B（warning）に編集し、サーバも B になる
    let drafts = applyAlertRuleEdit({}, rule(), { alert_level: 'warning', name: 'Renamed' })
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'warning' })])
    expect(drafts[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: false })
    // その後サーバが C（error）になっても、古い B は重ならず、競合にもならない
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error' })])
    expect(drafts[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: false })
    expect(draftValues(rule({ alert_level: 'error' }), drafts[key]).alert_level).toBe('error')
  })

  it('変えた項目がすべてサーバと同じになったら下書きごと捨てる', () => {
    let drafts = applyAlertRuleEdit({}, rule(), { alert_level: 'warning' })
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'warning' })])
    expect(drafts).toEqual({})
  })

  it('元の値に戻した項目は残らないので、後でサーバが変わっても上書きしない', () => {
    let drafts = applyAlertRuleEdit({}, rule(), { alert_level: 'warning', name: 'Renamed' })
    drafts = applyAlertRuleEdit(drafts, rule(), { alert_level: 'critical' })
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error' })])
    expect(drafts[key]).toMatchObject({ edits: { name: 'Renamed' }, conflict: false })
  })

  it('一覧から消えたルールと、id が使い回されたルールの下書きは捨てる', () => {
    const drafts = applyAlertRuleEdit({}, rule(), { name: 'Renamed' })
    expect(reconcileAlertRuleDrafts(drafts, [])).toEqual({})
    const reused = rule({ name: 'New rule', created_at: '2026-10-10T00:00:00Z' })
    const next = reconcileAlertRuleDrafts(drafts, [reused])
    expect(next).toEqual({})
    expect(draftValues(reused, next[draftKey(reused)]).name).toBe('New rule')
  })

  it('競合の後に変えた項目を元に戻したら、下書きごと捨てる', () => {
    let drafts = applyAlertRuleEdit({}, rule(), { alert_level: 'warning' })
    drafts = reconcileAlertRuleDrafts(drafts, [rule({ alert_level: 'error' })])
    // base は読み直した error になっている
    drafts = applyAlertRuleEdit(drafts, rule({ alert_level: 'error' }), { alert_level: 'error' })
    expect(drafts).toEqual({})
  })

  it('障害パターンのまとめ方は、設定に無ければホストごととして扱い、同じ値に戻したら下書きから外す', () => {
    const pattern = rule({ rule_type: 'event_pattern', config: { pattern_ids: [], cooldown_minutes: 10 } })
    expect(draftValues(pattern, undefined).grouping).toBe('host')
    expect(draftValues(rule({ rule_type: 'event_pattern', config: { grouping: 'shared' } }), undefined).grouping)
      .toBe('shared')
    let drafts = applyAlertRuleEdit({}, pattern, { grouping: 'shared' })
    expect(drafts[key].edits).toEqual({ grouping: 'shared' })
    drafts = applyAlertRuleEdit(drafts, pattern, { grouping: 'host' })
    expect(drafts).toEqual({})
  })

  it('アラートの分け方は、省略と使えない値とほかの種類を種別ごととして扱い、サーバの同じ変更は競合にしない', () => {
    const config = (key_by?: unknown) => ({ config: { threshold: 80, ...(key_by === undefined ? {} : { key_by }) } })
    expect(draftValues(rule(config()), undefined).key_by).toBe('event_type')
    expect(draftValues(rule(config('host')), undefined).key_by).toBe('event_type')
    expect(draftValues(rule({ ...config('entity'), rule_type: 'event_pattern' }), undefined).key_by).toBe('event_type')
    expect(draftValues(rule(config('entity')), undefined).key_by).toBe('entity')
    const drafts = applyAlertRuleEdit({}, rule(config()), { key_by: 'entity' })
    expect(reconcileAlertRuleDrafts(drafts, [rule({ ...config('event_type'), revision: recentRevision })])[key])
      .toMatchObject({ edits: { key_by: 'entity' }, conflict: false })
    expect(reconcileAlertRuleDrafts(drafts, [rule({ ...config('entity'), revision: recentRevision })])).toEqual({})
  })

  it('まとめ方を編集中に、サーバが同じ値を明示したら競合にせず、同じ値に変わったら下書きを外す', () => {
    const pattern = rule({ rule_type: 'event_pattern', config: { pattern_ids: [] } })
    const drafts = applyAlertRuleEdit({}, pattern, { grouping: 'shared' })
    const reloaded = rule({
      rule_type: 'event_pattern', revision: recentRevision, config: { pattern_ids: [], grouping: 'host' },
    })
    // サーバで明示的に host にしただけ（値は同じ）なら競合にしない。
    expect(reconcileAlertRuleDrafts(drafts, [reloaded])[key].conflict).toBe(false)
    const sharedElsewhere = { ...reloaded, config: { pattern_ids: [], grouping: 'shared' } }
    expect(reconcileAlertRuleDrafts(drafts, [sharedElsewhere])).toEqual({})
  })
})

describe('続いた時間の条件の下書き（Issue #576 の A2）', () => {
  const metric = (config: Record<string, unknown>, revision = initialRevision) => rule({
    rule_type: 'metric_threshold', revision, config: { metric_key: 'm', threshold: 1, ...config },
  })

  it('使えない値を空にする編集を、変更として持つ', () => {
    const stored = metric({ for_minutes: '10' })
    expect(draftValues(stored, undefined).for_minutes).toBe('"10"')
    const drafts = applyAlertRuleEdit({}, stored, { for_minutes: '' })
    expect(drafts[key].edits).toEqual({ for_minutes: '' })
  })

  it('編集中にサーバーでも時間が変わったら競合にする', () => {
    const drafts = applyAlertRuleEdit({}, metric({ for_minutes: 10 }), { for_minutes: '20' })
    expect(reconcileAlertRuleDrafts(drafts, [metric({ for_minutes: 30 }, recentRevision)])[key].conflict).toBe(true)
  })

  it.each([
    ['１０', 10], // 同じ時間を、ほかの人が先に保存した
    ['0', 10], // 0 は空と同じで、何も変えていない
  ])('%j と入れている間にサーバーが %j になっても、競合にせず下書きを外す', (text, saved) => {
    const drafts = applyAlertRuleEdit({}, metric({}), { for_minutes: text })
    expect(reconcileAlertRuleDrafts(drafts, [metric({ for_minutes: saved }, recentRevision)])).toEqual({})
  })

  it('時間がサーバーで変わっていなければ、読み直しても打った 0 を欄に残す', () => {
    const drafts = applyAlertRuleEdit({}, metric({}), { for_minutes: '0' })
    expect(reconcileAlertRuleDrafts(drafts, [metric({ threshold: 2 }, recentRevision)])[key].edits).toEqual({ for_minutes: '0' })
  })
})

describe('状態と期限のルールの、出していない日数の下書き（Issue #576 の C3）', () => {
  const state = (config: AlertRuleDraftSource['config'], patch: Partial<AlertRuleDraftSource> = {}) => rule({ rule_type: 'entity_state', config, ...patch })
  const withdrawn = () => {
    let drafts = applyAlertRuleEdit({}, state({ conditions: ['time_skew'] }), { conditions: ['time_skew', 'license'] })
    drafts = applyAlertRuleEdit(drafts, state({ conditions: ['time_skew'] }), { expiry_days: '60', name: 'Renamed' })
    return applyAlertRuleEdit(drafts, state({ conditions: ['time_skew'] }), { conditions: ['time_skew'] })
  }

  it.each([[{}], [{ expiry_days: 30 }]])('期限の条件を外した後に、サーバーで期限の条件と %j が足されても、復活も競合もしない', (days) => {
    const reloaded = state({ conditions: ['time_skew', 'license'], ...days }, { revision: recentRevision })
    const drafts = reconcileAlertRuleDrafts(withdrawn(), [reloaded])
    expect(drafts[key]).toMatchObject({ conflict: false, edits: { name: 'Renamed' } })
    expect(drafts[key].edits).not.toHaveProperty('expiry_days')
  })

  it.each([[{}], [{ sensor_level: 'red' }]])('センサーの条件を外した後に、サーバーでセンサーの条件と %j が足されても、重さは復活も競合もしない', (level) => {
    const base = state({ conditions: ['time_skew'] })
    let drafts = applyAlertRuleEdit({}, base, { conditions: ['time_skew', 'sensor'], sensor_level: 'yellow', name: 'Renamed' })
    drafts = applyAlertRuleEdit(drafts, base, { conditions: ['time_skew'] })
    const reloaded = state({ conditions: ['time_skew', 'sensor'], ...level }, { revision: recentRevision })
    expect(reconcileAlertRuleDrafts(drafts, [reloaded])[key]).toMatchObject({ conflict: false, edits: { name: 'Renamed' } })
    expect(reconcileAlertRuleDrafts(drafts, [reloaded])[key].edits).not.toHaveProperty('sensor_level')
  })

  it('期限の条件を選んでいる間の日数は残し、サーバーでも変われば競合にする', () => {
    const drafts = applyAlertRuleEdit({}, state({ conditions: ['license'] }), { expiry_days: '60' })
    const same = state({ conditions: ['license'] }, { revision: recentRevision })
    expect(reconcileAlertRuleDrafts(drafts, [same])[key]).toMatchObject({ conflict: false, edits: { expiry_days: '60' } })
    const changed = state({ conditions: ['license'], expiry_days: 30 }, { revision: recentRevision })
    expect(reconcileAlertRuleDrafts(drafts, [changed])[key].conflict).toBe(true)
  })
})

describe('平常との比較のルールの、除く種別の下書き（Issue #576 の D2）', () => {
  const baseline = (types?: unknown, revision = initialRevision) => rule({
    rule_type: 'baseline_unusual', revision, config: types === undefined ? {} : { exclude_event_types: types },
  })
  const edited = (text: string) => applyAlertRuleEdit({}, baseline(['a']), { exclude_event_types: text })

  it('打っている途中の改行を残す', () => {
    const drafts = edited('a\n')
    expect(draftValues(baseline(['a']), drafts[key]).exclude_event_types).toBe('a\n')
    expect(reconcileAlertRuleDrafts(drafts, [baseline(['a'], recentRevision)])[key].edits).toEqual({ exclude_event_types: 'a\n' })
  })

  it('サーバーが同じ種別になったら、書き方が違っても下書きを捨てる', () => {
    expect(reconcileAlertRuleDrafts(edited('b\n\n a '), [baseline(['a', 'b'], recentRevision)])).toEqual({})
  })

  it('サーバーで別の種別に変わったら、下書きを残して競合にする', () => {
    const next = reconcileAlertRuleDrafts(edited('a\nb'), [baseline(['c'], recentRevision)])
    expect(next[key]).toMatchObject({ conflict: true, edits: { exclude_event_types: 'a\nb' } })
  })

  it('空白だけの違いは、サーバーで変わった値を上書きしない', () => {
    expect(reconcileAlertRuleDrafts(edited('a\n'), [baseline(undefined, recentRevision)])).toEqual({})
  })
})
