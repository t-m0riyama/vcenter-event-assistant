/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { roleAtLeast } from '../../auth/roles'
import { AlertRulesPanel } from './AlertRulesPanel'

const revision = '81d535f3-9d2b-4050-a276-284566833a48'
const nextRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'
const WEBHOOKS = [{ name: 'ops', format: 'json' }, { name: 'chat', format: 'teams' }]
const NO_MAIL = /^メールが通知先に無いため、このルールの発火のメールは届きません。/
const NOT_DELIVERED = /^今の設定では、このルールの発火はどこにも届きません。/
const NOWHERE = /^通知先がありません。このルールの発火は、どこにも知らせません（通知履歴には残ります）。/
const EARLIER = /前に知らせたアラートの回復などは、知らせた先に届くことがあります。$/

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

function rule(targets: string[] | null | undefined, patch: Record<string, unknown> = {}) {
  return {
    id: 8, name: 'Score', rule_type: 'event_score', is_enabled: true, alert_level: 'error', config: { threshold: 60, cooldown_minutes: 10 },
    created_at: '2026-10-01T00:00:00Z', revision, notify_targets: targets, ...patch,
  }
}

function serve(initial: Record<string, unknown>[], webhooks: () => Response | Promise<Response> = () => jsonResponse(WEBHOOKS)) {
  let rules = initial
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/alerts/webhooks') return webhooks()
    if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
    if (url === '/api/event-patterns') return jsonResponse([])
    if (!init?.method || init.method === 'GET') return jsonResponse(rules)
    const body = JSON.parse(String(init.body))
    if (init.method === 'POST') {
      rules = [...rules, rule(null, { ...body, id: 1 })]
      return jsonResponse(rules[rules.length - 1], 201)
    }
    delete body.revision
    rules = rules.map((r) => ({ ...r, ...body, revision: nextRevision }))
    return jsonResponse(rules[0])
  })
  vi.stubGlobal('fetch', fetchMock)
  return (method: string) => fetchMock.mock.calls
    .filter((c) => (c[1] as RequestInit | undefined)?.method === method)
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)))
}

/** 行を開き、送り先を読み終えるまで待つ。 */
async function openRow(settled: RegExp = /サーバー管理者が ALERT_WEBHOOKS に設定したものです。$/) {
  const summary = await screen.findByLabelText(/^Score、/)
  fireEvent.click(summary)
  const edit = within(summary.closest('li')!)
  await edit.findByText(settled)
  return { summary, edit, field: within(edit.getByRole('group', { name: 'Score の通知先' })) }
}

const choices = (field: ReturnType<typeof within>) => field.getAllByRole('checkbox').map((box) => (
  `${(box as HTMLInputElement).checked ? '☑' : '☐'}${box.closest('label')!.textContent}`
))
const saveButton = (edit: ReturnType<typeof within>) => edit.getByRole('button', { name: '保存' })

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('通知先: 一覧の行（Issue #576 の E4）', () => {
  it.each([
    ['未設定', null, '通知先: メール', ['☑メール', '☐Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）']],
    ['欄の無い古い応答', undefined, '通知先: メール', ['☑メール', '☐Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）']],
    ['メールだけの指定', ['email'], '通知先: メール', ['☑メール', '☐Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）']],
    ['空', [], '通知先: なし', ['☐メール', '☐Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）']],
    ['Webhook だけ', ['webhook:chat'], '通知先: Webhook chat', ['☐メール', '☐Webhook ops（JSON 形式）', '☑Webhook chat（Teams 形式）']],
    ['設定に無い名前', ['webhook:gone', 'email'], '通知先: Webhook gone（設定に無い）、メール',
      ['☑メール', '☐Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）', '☑Webhook gone（サーバーの設定に無い）']],
  ])('%s: 今の値を出し、触らずに保存しても通知先を送らない', async (_name, targets, badge, expected) => {
    const bodies = serve([rule(targets)])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit, field } = await openRow()
    expect(summary).toHaveTextContent(badge)
    expect(choices(field)).toEqual(expected)
    expect(saveButton(edit)).toBeDisabled()
    // ほかの欄だけを変えた保存でも、通知先は送らない
    fireEvent.change(edit.getByLabelText('Score のしきい値'), { target: { value: '70' } })
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0]).not.toHaveProperty('notify_targets')
  })

  it.each([[null], [['email']], [['webhook:gone', 'email']]])('選んで元に戻すと、変更なしに戻る: %j', async (targets) => {
    serve([rule(targets)])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit, field } = await openRow()
    for (const name of ['Webhook ops（JSON 形式）', 'メール']) {
      const box = field.getByRole('checkbox', { name })
      fireEvent.click(box)
      expect(saveButton(edit)).toBeEnabled()
      fireEvent.click(box)
      expect(saveButton(edit)).toBeDisabled()
    }
  })

  it.each([
    ['event_score', { threshold: 60 }],
    ['entity_state', { conditions: ['time_skew'] }],
    ['baseline_unusual', {}],
  ])('%s: 選んで保存すると、通知先だけを送り、一覧に出す', async (rule_type, config) => {
    const bodies = serve([rule(null, { rule_type, config })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit, field } = await openRow()
    fireEvent.click(field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' }))
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(summary).toHaveTextContent('通知先: メール、Webhook ops'))
    expect(bodies('PATCH')).toEqual([{ revision, notify_targets: ['email', 'webhook:ops'] }])
    expect(summary).toHaveAccessibleName(/、有効、通知先: メール、Webhook ops$/)
  })

  it('設定に無い名前は、ほかの通知先を変えても残り、外しても選び直せる', async () => {
    const bodies = serve([rule(['email', 'webhook:gone'])])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit, field } = await openRow()
    expect(field.getByText('サーバーの設定に無い送り先には届きません。通知履歴には「未送信」と残ります。')).toBeInTheDocument()
    const gone = field.getByRole('checkbox', { name: 'Webhook gone（サーバーの設定に無い）' })
    fireEvent.click(gone)
    expect(gone).not.toBeChecked()
    expect(field.queryByText(/設定に無い送り先には届きません/)).not.toBeInTheDocument()
    fireEvent.click(gone)
    fireEvent.click(field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' }))
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(new Set(bodies('PATCH')[0].notify_targets)).toEqual(new Set(['email', 'webhook:gone', 'webhook:ops']))
  })

  it('メールを外すとメールが届かないこと、空にするとどこにも知らせないことを、見える文字で読み上げる', async () => {
    const bodies = serve([rule(['email', 'webhook:ops'])])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit, field } = await openRow()
    expect(field.queryByText(NO_MAIL)).not.toBeInTheDocument()
    fireEvent.click(field.getByRole('checkbox', { name: 'メール' }))
    expect(field.getByText(NO_MAIL)).toHaveTextContent(EARLIER)
    expect(field.getByText(NO_MAIL).closest('[aria-live="polite"]')).not.toBeNull()
    fireEvent.click(field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' }))
    expect(field.queryByText(NO_MAIL)).not.toBeInTheDocument()
    expect(field.getByText(NOWHERE)).toHaveTextContent(EARLIER)
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].notify_targets).toEqual([])
  })

  it('選んだ先が全部設定に無ければ、どこにも届かないと書く。1 つでも設定にあるか、読めていなければ書かない', async () => {
    serve([rule(['webhook:gone'])])
    const { unmount } = render(<AlertRulesPanel onError={vi.fn()} />)
    const { field } = await openRow()
    expect(field.getByText(NOT_DELIVERED)).toHaveTextContent(EARLIER)
    expect(field.queryByText(NO_MAIL)).not.toBeInTheDocument()
    fireEvent.click(field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' }))
    expect(field.queryByText(NOT_DELIVERED)).not.toBeInTheDocument()
    expect(field.getByText(NO_MAIL)).toBeInTheDocument()
    unmount()

    serve([rule(['webhook:gone'])], () => jsonResponse({ detail: 'x' }, 500))
    render(<AlertRulesPanel onError={vi.fn()} />)
    const unread = await openRow(/^Webhook の送り先を取得できませんでした。/)
    expect(unread.field.queryByText(NOT_DELIVERED)).not.toBeInTheDocument()
    expect(unread.field.getByText(NO_MAIL)).toBeInTheDocument()
  })

  it('編集の間にサーバーで通知先が変わったら、上書きせずに競合にする', async () => {
    let targets: string[] | null = null
    let currentRevision = revision
    const base = serve([rule(null)])
    const inner = globalThis.fetch
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/alerts/rules' && !init?.method) return jsonResponse([rule(targets, { revision: currentRevision })])
      if (init?.method === 'POST') {
        targets = ['email', 'webhook:chat']
        currentRevision = nextRevision
      }
      return inner(url, init)
    }))
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit, field } = await openRow()
    fireEvent.click(field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' }))
    // 追加の後の読み直しで、ほかの操作の変更が届く
    fireEvent.change(screen.getByLabelText('ルール名', { selector: 'form input' }), { target: { value: 'Other' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(summary).toHaveTextContent('ほかの操作で変更あり'))
    expect(saveButton(edit)).toBeDisabled()
    expect(base('PATCH')).toEqual([])
  })
})

describe('通知先: 送り先を読めないとき', () => {
  it.each([
    ['失敗', () => jsonResponse({ detail: 'x' }, 500), /^Webhook の送り先を取得できませんでした。/],
    ['形の違う応答', () => jsonResponse([{ id: 1, name: 'Score' }]), /^Webhook の送り先を取得できませんでした。/],
    ['読み込み中', () => new Promise<Response>(() => {}), /^Webhook の送り先を読み込み中…$/],
  ])('%s: メールと保存してある名前を出し、設定に無いとは書かない', async (_name, webhooks, hint) => {
    serve([rule(['email', 'webhook:ops'])], webhooks)
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const { summary, field } = await openRow(hint)
    expect(choices(field)).toEqual(['☑メール', '☑Webhook ops'])
    expect(summary).not.toHaveTextContent('設定に無い')
    expect(onError).not.toHaveBeenCalledWith(expect.stringMatching(/./))
  })

  it.each([
    ['失敗', () => jsonResponse({ detail: 'x' }, 500), /^Webhook の送り先を取得できませんでした。/],
    ['読み込み中', () => new Promise<Response>(() => {}), /^Webhook の送り先を読み込み中…$/],
  ])('%s: 保存しても Webhook の名前が消えない', async (_name, webhooks, hint) => {
    const bodies = serve([rule(['email', 'webhook:ops'])], webhooks)
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit, field } = await openRow(hint)
    fireEvent.change(edit.getByLabelText('Score のしきい値'), { target: { value: '70' } })
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(summary).toHaveTextContent('スコア 70 以上'))
    expect(bodies('PATCH')).toHaveLength(1)
    expect(bodies('PATCH')[0]).not.toHaveProperty('notify_targets')
    const mail = field.getByRole('checkbox', { name: 'メール' })
    await waitFor(() => expect(mail).toBeEnabled())
    fireEvent.click(mail)
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1]).toEqual({ revision: nextRevision, notify_targets: ['webhook:ops'] })
  })

  it('0 件: メールだけを出し、設定のしかたを案内する', async () => {
    serve([rule(null)], () => jsonResponse([]))
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit, field } = await openRow(/^Webhook の送り先は、サーバーに設定されていません。/)
    expect(choices(field)).toEqual(['☑メール'])
    expect(edit.getByRole('group', { name: 'Score の通知先' })).toHaveAccessibleDescription(/ALERT_WEBHOOKS に設定すると、ここに出ます。$/)
  })
})

it.each(['viewer', 'operator'] as const)('%s: 通知先を見られるが、変えられない', async (role) => {
  serve([rule(['webhook:ops'])])
  render(
    <AuthContext.Provider value={{
      me: { ...AUTH_DISABLED_ME, auth_enabled: true, role }, hasRole: (needed) => roleAtLeast(role, needed),
      login: vi.fn(), logout: vi.fn(),
    }}>
      <AlertRulesPanel onError={vi.fn()} />
    </AuthContext.Provider>,
  )
  const { summary, field } = await openRow()
  expect(summary).toHaveTextContent('通知先: Webhook ops')
  expect(choices(field)).toEqual(['☐メール', '☑Webhook ops（JSON 形式）', '☐Webhook chat（Teams 形式）'])
  for (const box of field.getAllByRole('checkbox')) expect(box).toBeDisabled()
  expect(screen.queryByRole('group', { name: '通知先' })).not.toBeInTheDocument()
})

describe('通知先: 追加', () => {
  const add = (name: string) => {
    fireEvent.change(screen.getByLabelText('ルール名', { selector: 'form input' }), { target: { value: name } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
  }

  it('既定はメールだけで、送らない。選ぶと送り、次のルールには引き継がない', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const field = within(await screen.findByRole('group', { name: '通知先' }))
    const ops = await field.findByRole('checkbox', { name: 'Webhook ops（JSON 形式）' })
    const mail = field.getByRole('checkbox', { name: 'メール' })
    fireEvent.click(ops)
    fireEvent.click(ops)
    add('Default')
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0]).not.toHaveProperty('notify_targets')
    await waitFor(() => expect(screen.getByRole('button', { name: '追加' })).toBeEnabled())
    fireEvent.click(ops)
    fireEvent.click(mail)
    expect(field.getByText(NO_MAIL)).not.toHaveTextContent(EARLIER)
    add('Chosen')
    await waitFor(() => expect(bodies('POST')).toHaveLength(2))
    expect(bodies('POST')[1].notify_targets).toEqual(['webhook:ops'])
    await waitFor(() => expect(mail).toBeChecked())
    expect(ops).not.toBeChecked()
  })
})
