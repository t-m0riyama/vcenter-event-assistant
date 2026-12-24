/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { alertRuleRowSchema, alertRulesFileSchema, buildAlertRulesExportPayload } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { roleAtLeast } from '../../auth/roles'
import { AlertRulesPanel } from './AlertRulesPanel'

const revision = '81d535f3-9d2b-4050-a276-284566833a48'
const nextRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'
const DAYS = '期限の何日前から知らせるか（日）'
const LEVEL = '知らせるセンサーの重さ'
const EVIDENCE = '発火の時点の材料を保存する'
const REMOVING = '保存すると、外した条件で発火中のアラートを、次の評価で通知を出さずに解消します。'
const EXPIRY = ['host_certificate', 'vcenter_certificate', 'license']
const json = (data: unknown, status = 200) => (
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
)

function rule(config: Record<string, unknown>, patch: Record<string, unknown> = {}) {
  return {
    id: 8, name: 'State', rule_type: 'entity_state', is_enabled: true, alert_level: 'error', config,
    created_at: '2026-10-01T00:00:00Z', revision, ...patch,
  }
}

/** `reject` は、変更の要求への 422 の理由。 */
function serve(initial: Record<string, unknown>[], reject?: string) {
  let rules = initial
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return json({ metrics: [] })
    if (url === '/api/event-patterns') return json([])
    if (!init?.method || init.method === 'GET') return json(rules)
    if (reject) return json({ detail: reject }, 422)
    const body = JSON.parse(String(init.body))
    delete body.revision
    if (init.method === 'POST') {
      rules = [...rules, rule(body.config, { ...body, id: 1 })]
      return json(rules[rules.length - 1], 201)
    }
    rules = rules.map((r) => (url.endsWith(`/${r.id}`) ? { ...r, ...body, revision: nextRevision } : r))
    return json(rules.find((r) => url.endsWith(`/${r.id}`)))
  })
  vi.stubGlobal('fetch', fetchMock)
  const bodies = (method: string) => fetchMock.mock.calls
    .filter((call) => call[1]?.method === method)
    .map((call) => JSON.parse(String(call[1]!.body)))
  /** ほかの人の変更（次の読み直しで届く）。 */
  const replace = (fn: (r: Record<string, unknown>) => Record<string, unknown>) => { rules = rules.map(fn) }
  return Object.assign(bodies, { replace })
}

async function openRow() {
  const summary = await screen.findByLabelText(/^State、/)
  fireEvent.click(summary)
  return { summary, edit: within(summary.closest('li')!) }
}

const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } })
const saveButton = (edit: ReturnType<typeof within>) => edit.getByRole('button', { name: '保存' })
const box = (scope: ReturnType<typeof within>, name: string) => scope.getByRole('checkbox', { name })
const checked = (scope: ReturnType<typeof within>) => (
  within(scope.getByRole('group', { name: /条件$/ })).getAllByRole('checkbox', { checked: true }).map((input) => input.closest('label')!.textContent)
)

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('状態と期限のルール: 追加（Issue #576 の C3）', () => {
  async function openAdd(onError = vi.fn()) {
    const view = render(<AlertRulesPanel onError={onError} />)
    const type = await screen.findByRole('combobox', { name: 'タイプ' })
    const form = within(view.container.querySelector('form')!)
    change(type, 'entity_state')
    change(form.getByLabelText('ルール名'), 'State')
    return { type, form, onError }
  }
  const add = (form: ReturnType<typeof within>) => fireEvent.click(form.getByRole('button', { name: '追加' }))

  it('種類を選ぶと条件の欄を出し、選んだ条件だけを送る。次のルールには引き継がない', async () => {
    const bodies = serve([])
    const { type, form } = await openAdd()
    expect(within(type).getByRole('option', { selected: true })).toHaveTextContent('状態と期限')
    expect(form.queryByLabelText(/しきい値|再通知間隔|まとめ方|分け方|までの時間/)).toBeNull()
    const group = form.getByRole('group', { name: '条件' })
    expect(within(group).getAllByRole('checkbox').map((input) => input.closest('label')!.textContent)).toEqual([
      'ホストの時刻のずれ', 'NTP サーバーの設定なし', 'NTP サービスの停止', '届かないマウント', 'センサーの異常',
      'ホストの証明書の期限', 'vCenter の証明書の期限', 'ライセンスの期限',
    ])
    expect(within(group).queryAllByRole('checkbox', { checked: true })).toHaveLength(0)
    expect(group).toHaveAccessibleDescription(/2 回続けて同じ結果.*「データ古い」を知らせます。.*10 分に 20 件まで.*手では解消できません。/)
    expect(box(form, '届かないマウント')).toHaveAccessibleDescription('マウントしているのに届かないデータストアがある。')
    expect(box(form, EVIDENCE)).toHaveAccessibleDescription(/その対象に絞って保存します。対象が vCenter のとき/)

    fireEvent.click(box(form, 'ホストの時刻のずれ'))
    fireEvent.click(box(form, '届かないマウント'))
    expect(form.queryByLabelText(DAYS)).toBeNull()
    add(form)
    await waitFor(() => expect(bodies('POST')).toEqual([{
      name: 'State', rule_type: 'entity_state', alert_level: 'warning', config: { conditions: ['time_skew', 'mount_inaccessible'] },
    }]))
    expect(await screen.findByLabelText('State、警告、状態と期限、有効')).toHaveTextContent('ホストの時刻のずれ、届かないマウント')
    await waitFor(() => expect(within(group).queryAllByRole('checkbox', { checked: true })).toHaveLength(0))
  })

  it.each([['', {}], ['６０', { expiry_days: 60 }]])('期限の条件では日数の欄を出し、%j を送る', async (text, days) => {
    const bodies = serve([])
    const { form } = await openAdd()
    fireEvent.click(box(form, 'ライセンスの期限'))
    fireEvent.click(box(form, EVIDENCE))
    const field = form.getByLabelText(DAYS)
    expect(field).toHaveAccessibleDescription(/空のときは、サーバーの設定.*既定 30 日/)
    change(field, text)
    add(form)
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ conditions: ['license'], capture_evidence: true, ...days })
  })

  it.each([['red', {}], ['yellow', { sensor_level: 'yellow' }]])('センサーの条件では重さの欄を出し、%s を選んで送る。次のルールは赤だけに戻る', async (level, sent) => {
    const bodies = serve([])
    const { form } = await openAdd()
    expect(form.queryByLabelText(LEVEL)).toBeNull()
    fireEvent.click(box(form, 'センサーの異常'))
    const field = form.getByLabelText(LEVEL)
    expect(field).toHaveValue('red')
    expect(field).toHaveAccessibleDescription(/センサーの情報を返さないホストは判定できず、知らせません。/)
    change(field, level)
    field.focus()
    add(form)
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ conditions: ['sensor'], ...sent })
    // 消える欄にあったフォーカスは、ルール名へ移す。
    await waitFor(() => expect(form.queryByLabelText(LEVEL)).toBeNull())
    expect(form.getByLabelText('ルール名')).toHaveFocus()
    fireEvent.click(box(form, 'センサーの異常'))
    expect(form.getByLabelText(LEVEL)).toHaveValue('red')
  })

  it('重さの 422 は欄に出し、選び直すと消す', async () => {
    serve([], 'entity_state config.sensor_level must be "red" or "yellow"')
    const { form } = await openAdd()
    fireEvent.click(box(form, 'センサーの異常'))
    add(form)
    const field = form.getByLabelText(LEVEL)
    await waitFor(() => expect(field).toHaveAttribute('aria-invalid', 'true'))
    expect(field).toHaveAccessibleDescription(/^サーバーが受け付けない重さです。/)
    change(field, 'yellow')
    expect(field).not.toHaveAttribute('aria-invalid')
  })

  it('条件が無い・日数が範囲の外なら、送らずに理由を出して欄へ移る。直すと消える', async () => {
    const bodies = serve([])
    const { form } = await openAdd()
    add(form)
    const first = box(form, 'ホストの時刻のずれ')
    expect(first).toHaveFocus()
    expect(first).toHaveAttribute('aria-invalid', 'true')
    expect(first).toHaveAccessibleDescription(/^条件を 1 つ以上選んでください。/)
    expect(form.getByRole('group', { name: '条件' })).toHaveAccessibleDescription(/^条件を 1 つ以上選んでください。/)
    fireEvent.click(box(form, 'ライセンスの期限'))
    expect(form.queryByText('条件を 1 つ以上選んでください。')).toBeNull()
    expect(first).not.toHaveAttribute('aria-invalid')

    change(form.getByLabelText(DAYS), '0')
    add(form)
    expect(form.getByLabelText(DAYS)).toHaveFocus()
    expect(form.getByLabelText(DAYS)).toHaveAccessibleDescription(/^1〜3650 の整数（日）で入力してください。/)
    // 期限の条件を外せば、隠れた誤りでは止めない。
    fireEvent.click(box(form, 'ライセンスの期限'))
    fireEvent.click(first)
    add(form)
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ conditions: ['time_skew'] })
  })

  it.each([
    ['event_score', { threshold: 60, cooldown_minutes: 10 }],
    ['metric_threshold', { metric_key: 'host.cpu.usage_pct', threshold: 60 }],
    ['event_pattern', { pattern_ids: [], cooldown_minutes: 10 }],
  ])('条件と日数を選んだ後に %s へ切り替えると、送らず、理由も残さない', async (other, config) => {
    const bodies = serve([])
    const { type, form } = await openAdd()
    fireEvent.click(box(form, 'ライセンスの期限'))
    change(form.getByLabelText(DAYS), 'x')
    add(form)
    change(type, other)
    expect(form.queryByRole('group', { name: '条件' })).toBeNull()
    // 戻すと値は残り、前の理由は消えている。
    change(type, 'entity_state')
    expect(form.getByLabelText(DAYS)).toHaveValue('x')
    expect(form.getByLabelText(DAYS)).not.toHaveAttribute('aria-invalid')
    fireEvent.click(box(form, 'ライセンスの期限'))
    add(form)
    expect(form.getByText('条件を 1 つ以上選んでください。')).toBeInTheDocument()
    change(type, other)
    change(type, 'entity_state')
    expect(form.queryByText('条件を 1 つ以上選んでください。')).toBeNull()
    change(type, other)
    add(form)
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0]).toMatchObject({ rule_type: other })
    expect(bodies('POST')[0].config).toEqual(config)
  })

  it.each(['event_score', 'metric_threshold', 'event_pattern'])('%s の値を変えてから切り替えても、条件だけを送る', async (other) => {
    const bodies = serve([])
    const { type, form } = await openAdd()
    change(type, other)
    if (other === 'event_score') change(form.getByLabelText('アラートの分け方'), 'entity')
    if (other === 'metric_threshold') change(form.getByLabelText('発火までの時間（分）'), 'x')
    if (other === 'event_pattern') change(form.getByLabelText('通知のまとめ方'), 'shared')
    else change(form.getByLabelText('しきい値'), '999')
    change(type, 'entity_state')
    fireEvent.click(box(form, 'NTP サービスの停止'))
    add(form)
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ conditions: ['ntp_not_running'] })
  })

  it('サーバーが条件を断ったら、条件の欄に日本語で理由を出し、帯には出さない', async () => {
    serve([], 'unknown entity_state conditions: license')
    const { form, onError } = await openAdd()
    fireEvent.click(box(form, 'ライセンスの期限'))
    add(form)
    expect(await form.findByText('サーバーが受け付けない条件があります（ライセンスの期限）。外してから保存してください。')).toBeInTheDocument()
    // 誤りの印とフォーカスは、断られた条件に付ける（先頭の無関係な条件ではない）。
    await waitFor(() => expect(box(form, 'ライセンスの期限')).toHaveFocus())
    expect(box(form, 'ライセンスの期限')).toHaveAttribute('aria-invalid', 'true')
    expect(box(form, 'ホストの時刻のずれ')).not.toHaveAttribute('aria-invalid')
    // 空の文は、一覧の読み込みで帯を消す呼び出し。
    expect(onError).not.toHaveBeenCalledWith(expect.stringMatching(/./))
  })
})

describe('状態と期限のルール: 行の編集（Issue #576 の C3）', () => {
  it('保存済みの値を欄に出す。変えて戻すと、変更なしに戻る', async () => {
    serve([rule({ conditions: [...EXPIRY, 'time_skew'], expiry_days: 14, capture_evidence: true })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    expect(summary).toHaveAccessibleName('State、エラー、状態と期限、有効、材料を保存')
    expect(summary).toHaveTextContent('期限の 14 日前から・ホストの証明書の期限、vCenter の証明書の期限、ライセンスの期限、ホストの時刻のずれ')
    expect(checked(edit)).toEqual(['ホストの時刻のずれ', 'ホストの証明書の期限', 'vCenter の証明書の期限', 'ライセンスの期限'])
    expect(edit.getByLabelText(`State の${DAYS}`)).toHaveValue('14')
    expect(box(edit, `State の${EVIDENCE}`)).toBeChecked()
    expect(edit.queryByLabelText(/しきい値|再通知間隔/)).toBeNull()
    expect(saveButton(edit)).toBeDisabled()
    const live = edit.getByRole('group', { name: 'State の条件' }).querySelector('[aria-live="polite"]')
    expect(live).toBeEmptyDOMElement()

    fireEvent.click(box(edit, 'ホストの証明書の期限'))
    expect(saveButton(edit)).toBeEnabled()
    expect(edit.getByText(REMOVING)).toBeInTheDocument()
    // 外したチェックに結び付け、常設の領域でも知らせる。
    expect(box(edit, 'ホストの証明書の期限')).toHaveAccessibleDescription(new RegExp(REMOVING))
    expect(box(edit, 'ライセンスの期限')).not.toHaveAccessibleDescription(new RegExp(REMOVING))
    expect(edit.getByText(REMOVING).closest('[aria-live="polite"]')).toBe(live)
    fireEvent.click(box(edit, 'ホストの証明書の期限'))
    expect(edit.queryByText(REMOVING)).toBeNull()
    change(edit.getByLabelText(`State の${DAYS}`), '１４')
    expect(saveButton(edit)).toBeDisabled()
  })

  it.each([
    ['名前だけ', (edit: ReturnType<typeof within>) => change(edit.getByLabelText('State のルール名'), 'State 2'), { name: 'State 2' }],
    ['レベルだけ', (edit: ReturnType<typeof within>) => change(edit.getByLabelText('State のアラートレベル'), 'critical'), { alert_level: 'critical' }],
    ['有効だけ', (edit: ReturnType<typeof within>) => fireEvent.click(box(edit, 'State を有効にする')), { is_enabled: false }],
    ['材料だけ', (edit: ReturnType<typeof within>) => fireEvent.click(box(edit, `State の${EVIDENCE}`)),
      { config: { conditions: EXPIRY, expiry_days: 14, capture_evidence: false } }],
    ['条件を足す', (edit: ReturnType<typeof within>) => fireEvent.click(box(edit, '届かないマウント')),
      { config: { conditions: [...EXPIRY, 'mount_inaccessible'], expiry_days: 14 } }],
    ['日数を変える', (edit: ReturnType<typeof within>) => change(edit.getByLabelText(`State の${DAYS}`), '60'),
      { config: { conditions: EXPIRY, expiry_days: 60 } }],
    ['日数を空にする', (edit: ReturnType<typeof within>) => change(edit.getByLabelText(`State の${DAYS}`), ''),
      { config: { conditions: EXPIRY } }],
  ])('%s: ほかの設定を変えずに送る', async (_name, act, sent) => {
    const bodies = serve([rule({ conditions: EXPIRY, expiry_days: 14, capture_evidence: true })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    act(edit)
    fireEvent.click(saveButton(edit))
    // 材料の保存は、触っていなければ送らない（サーバーが今の値を保つ）。
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, ...sent }]))
  })

  it('期限の条件が無いのに残った日数は、材料だけを変えたときも外して送る', async () => {
    const bodies = serve([rule({ conditions: ['time_skew'], expiry_days: 14 })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    fireEvent.click(box(edit, `State の${EVIDENCE}`))
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, config: { conditions: ['time_skew'], capture_evidence: true } }]))
  })

  it.each([
    ['重さを黄にする', {}, (edit: ReturnType<typeof within>) => change(edit.getByLabelText(`State の${LEVEL}`), 'yellow'),
      { conditions: ['time_skew', 'sensor'], sensor_level: 'yellow' }],
    ['重さを赤に戻す', { sensor_level: 'yellow' }, (edit: ReturnType<typeof within>) => change(edit.getByLabelText(`State の${LEVEL}`), 'red'),
      { conditions: ['time_skew', 'sensor'] }],
    ['センサーの条件を外す', { sensor_level: 'yellow' }, (edit: ReturnType<typeof within>) => fireEvent.click(box(edit, 'センサーの異常')),
      { conditions: ['time_skew'] }],
    ['使えない重さが残っていて、ほかを変える', { sensor_level: 'green' }, (edit: ReturnType<typeof within>) => fireEvent.click(box(edit, `State の${EVIDENCE}`)),
      { conditions: ['time_skew', 'sensor'], capture_evidence: true }],
  ])('行の重さ: %s', async (_name, stored, act, config) => {
    const bodies = serve([rule({ conditions: ['time_skew', 'sensor'], ...stored })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    act(edit)
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, config }]))
  })

  // 無効の間は評価しないので、解消もしない。
  it('無効のルールで条件を外すと、有効に戻した後に解消すると書く', async () => {
    serve([rule({ conditions: ['time_skew', 'mount_inaccessible'] }, { is_enabled: false })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    fireEvent.click(box(edit, '届かないマウント'))
    expect(edit.queryByText(REMOVING)).toBeNull()
    expect(edit.getByText(/^保存すると、.*ルールを有効に戻した後の評価で、通知を出さずに解消します。$/)).toBeInTheDocument()
    fireEvent.click(box(edit, 'State を有効にする'))
    expect(edit.getByText(REMOVING)).toBeInTheDocument()
  })

  it('期限の条件を全部外すと、日数も外して送る。選び直すと元の日数が戻る', async () => {
    const bodies = serve([rule({ conditions: ['time_skew', 'license'], expiry_days: 14 })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    const license = box(edit, 'ライセンスの期限')
    fireEvent.click(license)
    expect(edit.queryByLabelText(`State の${DAYS}`)).toBeNull()
    fireEvent.click(license)
    expect(edit.getByLabelText(`State の${DAYS}`)).toHaveValue('14')
    fireEvent.click(license)
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, config: { conditions: ['time_skew'] } }]))
    await waitFor(() => expect(summary).toHaveTextContent('ホストの時刻のずれ'))
    expect(summary).not.toHaveTextContent('日前から')
  })

  it('期限を選んで日数を打ってから外すと、隠れた日数では変更にも誤りにもしない', async () => {
    const bodies = serve([rule({ conditions: ['time_skew'] })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    fireEvent.click(box(edit, 'ライセンスの期限'))
    change(edit.getByLabelText(`State の${DAYS}`), 'x')
    fireEvent.click(box(edit, 'ライセンスの期限'))
    expect(saveButton(edit)).toBeDisabled()
    fireEvent.click(box(edit, '届かないマウント'))
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, config: { conditions: ['time_skew', 'mount_inaccessible'] } }]))
  })

  it('条件を全部外すと、その場で理由を出し、保存を押しても送らずに欄へ移る', async () => {
    const bodies = serve([rule({ conditions: ['time_skew'] })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    fireEvent.click(box(edit, 'ホストの時刻のずれ'))
    expect(edit.getByRole('alert')).toHaveTextContent('条件を 1 つ以上選んでください。')
    fireEvent.click(saveButton(edit))
    expect(box(edit, 'ホストの時刻のずれ')).toHaveFocus()
    expect(bodies('PATCH')).toHaveLength(0)
  })

  it('この版で使えない条件と日数: 名前は変えられ、条件を変えるときは外して直すまで送らない', async () => {
    const stored = rule({ conditions: ['license', 'future_condition'], expiry_days: '30' })
    const bodies = serve([stored])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    expect(summary).toHaveTextContent('日数に使えない値あり・ライセンスの期限、future_condition')
    expect(box(edit, 'future_condition')).toBeChecked()
    expect(edit.getByText(/^この版で使えない条件（future_condition）は、判定していません。/)).toBeInTheDocument()
    change(edit.getByLabelText('State のルール名'), 'State 2')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, name: 'State 2' }]))

    await waitFor(() => expect(box(edit, '届かないマウント')).toBeEnabled())
    fireEvent.click(box(edit, '届かないマウント'))
    fireEvent.click(saveButton(edit))
    expect(box(edit, 'future_condition')).toHaveFocus()
    expect(box(edit, 'future_condition')).toHaveAttribute('aria-invalid', 'true')
    expect(box(edit, 'future_condition')).toHaveAccessibleDescription(/^この版で使えない条件（future_condition）/)
    expect(box(edit, 'ホストの時刻のずれ')).not.toHaveAttribute('aria-invalid')
    // 外しても欄は残り、入れ直せる（消えるとフォーカスを失い、戻せない）。
    fireEvent.click(box(edit, 'future_condition'))
    expect(box(edit, 'future_condition')).not.toBeChecked()
    expect(edit.queryByText(/^この版で使えない条件（/)).toBeNull()
    fireEvent.click(box(edit, 'future_condition'))
    expect(edit.getByText(/^この版で使えない条件（/)).toBeInTheDocument()
    fireEvent.click(box(edit, 'future_condition'))
    fireEvent.click(saveButton(edit))
    expect(edit.getByLabelText(`State 2 の${DAYS}`)).toHaveFocus()
    expect(bodies('PATCH')).toHaveLength(1)
    change(edit.getByLabelText(`State 2 の${DAYS}`), '30')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1].config).toEqual({ conditions: ['license', 'mount_inaccessible'], expiry_days: 30 })
  })

  it('取り下げた日数は、一覧の読み直しでサーバーに期限の条件が足されても送らない', async () => {
    const bodies = serve([rule({ conditions: ['time_skew'] }), rule({ threshold: 60 }, { id: 9, name: 'Other', rule_type: 'event_score' })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    fireEvent.click(box(edit, 'ライセンスの期限'))
    change(edit.getByLabelText(`State の${DAYS}`), '60')
    fireEvent.click(box(edit, 'ライセンスの期限'))
    change(edit.getByLabelText('State のルール名'), 'State 2')
    // ほかの人の変更の後、別の行の保存で一覧が読み直される。
    bodies.replace((r) => (r.id === 8 ? { ...r, config: { conditions: ['time_skew', 'license'] }, revision: nextRevision } : r))
    const other = within((await screen.findByLabelText(/^Other、/)).closest('li')!)
    change(other.getByLabelText('Other のしきい値'), '70')
    fireEvent.click(saveButton(other))
    await waitFor(() => expect(box(edit, 'ライセンスの期限')).toBeChecked())
    // 下書きは、読み直した一覧の描画の後で比べ直す。
    await waitFor(() => expect(edit.getByLabelText(`State の${DAYS}`)).toHaveValue(''))
    await waitFor(() => expect(saveButton(edit)).toBeEnabled())
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1]).toEqual({ revision: nextRevision, name: 'State 2' })
  })

  it('保存の 422 は、日数の欄に日本語で出し、直すと消える', async () => {
    serve([rule({ conditions: ['license'], expiry_days: 14 })], 'entity_state config.expiry_days must be an integer in 1..3650')
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow()
    const field = edit.getByLabelText(`State の${DAYS}`)
    change(field, '20')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(field).toHaveAccessibleDescription(/^1〜3650 の整数/))
    expect(field).toHaveAttribute('aria-invalid', 'true')
    change(field, '21')
    expect(field).not.toHaveAttribute('aria-invalid')
    // 空の文は、一覧の読み込みで帯を消す呼び出し。
    expect(onError).not.toHaveBeenCalledWith(expect.stringMatching(/./))
  })

  it('viewer には、欄を無効にして出す', async () => {
    serve([rule({ conditions: ['license'], expiry_days: 14 })])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} />
      </AuthContext.Provider>,
    )
    const { edit } = await openRow()
    expect(checked(edit)).toEqual(['ライセンスの期限'])
    for (const input of edit.getAllByRole('checkbox')) expect(input).toBeDisabled()
    // ほかの文字の欄と同じく、読み取り専用にする（キーボードで届く）。
    const days = edit.getByLabelText(`State の${DAYS}`)
    expect(days).toBeEnabled()
    expect(days).toHaveAttribute('readonly')
  })

  it.each([{ conditions: ['x'] }, { expiry_days: 30 }, { sensor_level: 'red' }])('ほかの種類に残った %j は、設定を送るときに外す', async (extra) => {
    const bodies = serve([rule({ threshold: 60, ...extra }, { rule_type: 'event_score' })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    change(edit.getByLabelText('State のしきい値'), '70')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, config: { threshold: 70 } }]))
  })

  it('書き出したファイルを、設定を変えずに読み込める', () => {
    const config = { conditions: ['time_skew', 'license'], expiry_days: 14, capture_evidence: true }
    const file = buildAlertRulesExportPayload([alertRuleRowSchema.parse(rule(config))])
    expect(alertRulesFileSchema.parse(JSON.parse(JSON.stringify(file))).rules[0]).toEqual({
      name: 'State', rule_type: 'entity_state', is_enabled: true, alert_level: 'error', config,
    })
  })
})
