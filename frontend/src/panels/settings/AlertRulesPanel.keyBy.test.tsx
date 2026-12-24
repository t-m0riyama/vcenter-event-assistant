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
const SCORE = { threshold: 60, cooldown_minutes: 10 }
const LABEL = 'アラートの分け方'
const SWITCH = /^保存すると、次の評価で、発火中のアラートを通知を出さずに解消します。/

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

function rule(config: Record<string, unknown>, patch: Record<string, unknown> = {}) {
  return {
    id: 8, name: 'Score', rule_type: 'event_score', is_enabled: true, alert_level: 'error', config,
    created_at: '2026-10-01T00:00:00Z', revision, ...patch,
  }
}

function serve(initial: Record<string, unknown>[]) {
  let rules = initial
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
    if (url === '/api/event-patterns') return jsonResponse([])
    if (!init?.method || init.method === 'GET') return jsonResponse(rules)
    const body = JSON.parse(String(init.body))
    if (url === '/api/alerts/rules/import') return jsonResponse({ rules_count: body.rules.length })
    if (init.method === 'POST') {
      rules = [...rules, rule(body.config, { ...body, id: 1 })]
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

async function openRow() {
  const summary = await screen.findByLabelText(/^Score、/)
  fireEvent.click(summary)
  return { summary, edit: within(summary.closest('li')!) }
}

const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } })
const saveButton = (edit: ReturnType<typeof within>) => edit.getByRole('button', { name: '保存' })

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('アラートの分け方: 追加（Issue #576 の B3）', () => {
  const newName = () => screen.getByLabelText('ルール名', { selector: 'form input' })
  const add = () => fireEvent.click(screen.getByRole('button', { name: '追加' }))

  it('既定は種別ごとで、キーを送らない', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await screen.findByLabelText('ルール名')
    const field = screen.getByLabelText(LABEL)
    expect(field).toHaveValue('event_type')
    expect(field).toHaveAccessibleDescription(/自動では解消しません。通知履歴の「解消」で、手で解消します。/)
    expect(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' })).toHaveAccessibleDescription(/対象で絞らず/)
    expect(within(field).getAllByRole('option').map((o) => o.textContent)).toEqual(['イベント種別ごと', '対象ごと'])
    change(newName(), 'Score')
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual(SCORE)
    expect(await screen.findByLabelText('Score、警告、イベントスコア、有効')).not.toHaveTextContent('対象ごと')
  })

  it('対象ごとを選ぶと key_by を送り、一覧の条件に出す。次のルールには引き継がない', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await screen.findByLabelText('ルール名')
    const field = screen.getByLabelText(LABEL)
    change(newName(), 'Score')
    change(field, 'entity')
    expect(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' }))
      .toHaveAccessibleDescription(/実行中のタスク・対象の状態・影響範囲など.*その対象に絞って保存します。/)
    // 要点は畳まずに出し、畳んだ説明とともに欄に結び付ける。追加では切り替えの注意を出さない。
    expect(field).toHaveAccessibleDescription(/^vCenter・対象.*通知を出さずに自動で解消します。 対象ごとでは、次のようになります。.*10 分に 20 件まで.*分け方を変えて保存すると、.*ルールが無効の間は解消しません（有効に戻した後の評価で解消します）。$/)
    expect(screen.getByText(/評価ウィンドウ（既定 1 時間）から無くなると/).closest('details')).toBeNull()
    expect(screen.getByText('分け方の説明').closest('details')).not.toHaveAttribute('open')
    expect(screen.queryByText(SWITCH)).not.toBeInTheDocument()
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ ...SCORE, key_by: 'entity' })
    expect(await screen.findByLabelText('Score、警告、イベントスコア、有効')).toHaveTextContent('スコア 60 以上・対象ごと')
    await waitFor(() => expect(field).toHaveValue('event_type'))
  })

  it.each([
    ['metric_threshold', { metric_key: 'host.cpu.usage_pct', threshold: 60 }],
    ['event_pattern', { pattern_ids: [], cooldown_minutes: 10 }],
  ])('対象ごとを選んだ後に %s へ切り替えると、欄を出さず送らない', async (type, config) => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await screen.findByLabelText('ルール名')
    change(newName(), 'Other')
    change(screen.getByLabelText(LABEL), 'entity')
    change(screen.getByLabelText('タイプ'), type)
    expect(screen.queryByLabelText(LABEL)).not.toBeInTheDocument()
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual(config)
  })
})

describe('アラートの分け方: 行の編集（Issue #576 の B3）', () => {
  it('キーの無いルールは種別ごととして出し、ほかの項目だけの保存ではキーを足さない', async () => {
    const bodies = serve([rule(SCORE)])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    const field = edit.getByLabelText(`Score の${LABEL}`)
    expect(field).toHaveValue('event_type')
    // 変えて戻すと、変更なしに戻る。
    change(field, 'entity')
    expect(saveButton(edit)).toBeEnabled()
    change(field, 'event_type')
    expect(saveButton(edit)).toBeDisabled()
    change(edit.getByLabelText('Score のしきい値'), '70')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0]).toEqual({ revision, config: { ...SCORE, threshold: 70 } })
  })

  it('対象ごとに変えるときは注意を出して key_by だけを足し、戻すときはキーを消す。知らないキーは残す', async () => {
    const bodies = serve([rule({ ...SCORE, future_key: 1 })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    const field = edit.getByLabelText(`Score の${LABEL}`)
    expect(edit.queryByText(SWITCH)).not.toBeInTheDocument()
    change(field, 'entity')
    // 行そのものも details なので、畳んだ説明の中に無いことだけを確かめる。
    expect(edit.getByText(SWITCH).closest('.alert-rule-key-by details')).toBeNull()
    // 注意と、畳んだ説明の同じ文を、2 回読み上げない。
    expect(field).toHaveAccessibleDescription(/ 保存すると、次の評価で、.*ルールが無効の間は解消しません/)
    expect(field).not.toHaveAccessibleDescription(/分け方を変えて保存すると/)
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0]).toEqual({ revision, config: { ...SCORE, future_key: 1, key_by: 'entity' } })
    await waitFor(() => expect(summary).toHaveTextContent('スコア 60 以上・対象ごと'))
    expect(edit.queryByText(SWITCH)).not.toBeInTheDocument()

    await waitFor(() => expect(field).toBeEnabled())
    change(field, 'event_type')
    expect(edit.getByText(SWITCH)).toBeInTheDocument()
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1].config).toEqual({ ...SCORE, future_key: 1 })
    await waitFor(() => expect(summary).not.toHaveTextContent('対象ごと'))
  })

  it('使えない値の残ったルールは種別ごととして出し、対象ごとに直せる', async () => {
    const bodies = serve([rule({ ...SCORE, key_by: 'host' })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    expect(summary).not.toHaveTextContent('対象ごと')
    const field = edit.getByLabelText(`Score の${LABEL}`)
    expect(field).toHaveValue('event_type')
    change(field, 'entity')
    fireEvent.click(saveButton(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ ...SCORE, key_by: 'entity' })
  })

  it.each([
    ['metric_threshold', { metric_key: 'host.cpu.usage_pct', threshold: 90, key_by: 'entity' }],
    ['event_pattern', { pattern_ids: [], cooldown_minutes: 10, key_by: 'entity' }],
  ])('%s のルールには、キーが残っていても欄も印も出さない', async (rule_type, config) => {
    serve([rule(config, { rule_type })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow()
    expect(edit.queryByLabelText(`Score の${LABEL}`)).not.toBeInTheDocument()
    expect(summary).not.toHaveTextContent('対象ごと')
  })

  it('再通知間隔の補足と材料の説明は、選んでいる分け方に合わせる', async () => {
    serve([rule(SCORE)])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow()
    const evidence = edit.getByRole('checkbox', { name: 'Score の発火の時点の材料を保存する' })
    expect(evidence).toHaveAccessibleDescription(/対象で絞らず、すべての vCenter の分です/)
    expect(edit.getByLabelText('Score の再通知間隔（分）。同じイベント種別が続く場合でも、メールはおおよそこの間隔で1通まで')).toBeInTheDocument()
    change(edit.getByLabelText(`Score の${LABEL}`), 'entity')
    expect(evidence).not.toHaveAccessibleDescription(/対象で絞らず/)
    expect(evidence).toHaveAccessibleDescription(/実行中のタスク・対象の状態・影響範囲など.*その対象に絞って保存します。対象の分からないイベントでは vCenter だけで絞り.*知らせなかった発火の材料は、保存しません。/)
    expect(edit.getByLabelText('Score の再通知間隔（分）。同じ対象・イベント種別が続く場合でも、メールはおおよそこの間隔で1通まで（解消の後も同じ）')).toBeInTheDocument()
  })

  it('viewer には選択を無効にして出す', async () => {
    serve([rule({ ...SCORE, key_by: 'entity' })])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} />
      </AuthContext.Provider>,
    )
    const { edit } = await openRow()
    expect(edit.getByLabelText(`Score の${LABEL}`)).toHaveValue('entity')
    expect(edit.getByLabelText(`Score の${LABEL}`)).toBeDisabled()
  })
})

describe('アラートの分け方: ファイルの読み込み（Issue #576 の B3）', () => {
  async function importFile(config: Record<string, unknown>, rule_type = 'event_score') {
    const bodies = serve([])
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const input = await screen.findByLabelText('アラートルール JSON を選択')
    const text = JSON.stringify({
      format: 'vea-alert-rules', version: 1,
      rules: [{ name: 'Score', rule_type, is_enabled: true, alert_level: 'error', config }],
    })
    fireEvent.change(input, { target: { files: [new File([text], 'rules.json', { type: 'application/json' })] } })
    return { bodies, onError }
  }

  it('使えない値は、送らずに理由を出す', async () => {
    const { bodies, onError } = await importFile({ ...SCORE, key_by: 'host' })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('1 件目のルール「Score」: key_by は "event_type"（イベント種別ごと）か "entity"（対象ごと）で指定してください。'),
    ))
    expect(bodies('POST')).toHaveLength(0)
  })

  it('使える値は、そのまま送る', async () => {
    const { bodies } = await importFile({ ...SCORE, key_by: 'entity' })
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].rules[0].config).toEqual({ ...SCORE, key_by: 'entity' })
  })
})
