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
const BASELINE = {
  id: 8, name: 'Usual', rule_type: 'baseline_unusual', is_enabled: true, alert_level: 'error',
  config: { exclude_event_types: ['vim.event.A', 'vim.event.B'], capture_evidence: true },
  created_at: '2026-10-01T00:00:00Z', revision,
}
const SCORE = { ...BASELINE, id: 9, name: 'Score', rule_type: 'event_score', config: { threshold: 60, exclude_event_types: ['x'] } }

function serve(initial: Record<string, unknown>[]) {
  let rules = initial
  const json = (data: unknown) => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return json({ metrics: [] })
    if (url === '/api/event-patterns') return json([])
    if (init?.method !== 'PATCH') return json(rules)
    const { revision: sent, ...body } = JSON.parse(String(init.body))
    expect(sent).toBe(revision)
    rules = rules.map((r) => (url.endsWith(`/${r.id}`) ? { ...r, ...body, revision: nextRevision } : r))
    return json(rules.find((r) => url.endsWith(`/${r.id}`)))
  })
  vi.stubGlobal('fetch', fetchMock)
  return () => fetchMock.mock.calls
    .filter((call) => call[1]?.method === 'PATCH')
    .map((call) => JSON.parse(String(call[1]!.body)))
}

async function openRow(name: string) {
  const summary = await screen.findByLabelText(new RegExp(`^${name}、`))
  fireEvent.click(summary)
  return { summary, edit: within(summary.closest('li')!) }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('平常との比較のルールの最小の画面（Issue #576 の PR D1）', () => {
  it('一覧に種類と、除く種別の件数を出す', async () => {
    serve([BASELINE, { ...BASELINE, id: 10, name: 'Plain', config: {} }, { ...BASELINE, id: 11, name: 'Broken', config: { exclude_event_types: 'x' } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary } = await openRow('Usual')
    expect(summary).toHaveAccessibleName('Usual、エラー、平常との比較、有効、材料を保存')
    expect(summary).toHaveTextContent('平常より多いイベント種別（除く種別 2 件）')
    for (const name of ['Plain', 'Broken']) {
      const { summary: other } = await openRow(name)
      expect(other).toHaveTextContent('平常より多いイベント種別')
      expect(other).not.toHaveTextContent('除く種別')
    }
  })

  it('追加の選択肢には出さない', async () => {
    serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const select = await screen.findByRole('combobox', { name: 'タイプ' })
    expect(within(select).getAllByRole('option').map((option) => (option as HTMLOptionElement).value)).toEqual([
      'event_score', 'metric_threshold', 'event_pattern', 'entity_state',
    ])
  })

  it('名前・レベル・有効だけを編集でき、保存で設定を送らない', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(edit.queryByLabelText(/しきい値|再通知間隔|メトリクスキー|アラートの分け方|まとめ方|発火の時点の材料/)).toBeNull()
    expect(edit.getAllByRole('checkbox')).toHaveLength(1)
    expect(edit.getByText(/除く種別と、発火の時点の材料の保存は、この画面ではまだ変更できません/)).toBeInTheDocument()
    expect(edit.getByRole('button', { name: '保存' })).toBeDisabled()
    fireEvent.change(edit.getByLabelText('Usual のルール名'), { target: { value: 'Usual 2' } })
    fireEvent.change(edit.getByLabelText('Usual のアラートレベル'), { target: { value: 'critical' } })
    fireEvent.click(edit.getByLabelText('Usual を有効にする'))
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([
      { revision, name: 'Usual 2', alert_level: 'critical', is_enabled: false },
    ]))
    expect(await screen.findByLabelText('Usual 2、クリティカル、平常との比較、無効、材料を保存')).toHaveTextContent('除く種別 2 件')
  })

  it('viewer には変更できない形で出す', async () => {
    serve([BASELINE])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} />
      </AuthContext.Provider>,
    )
    const { edit } = await openRow('Usual')
    expect(edit.getByLabelText('Usual のルール名')).toHaveAttribute('readonly')
    expect(edit.getByLabelText('Usual を有効にする')).toBeDisabled()
    expect(edit.queryByRole('button', { name: '保存' })).toBeNull()
    expect(edit.queryByText(/この画面ではまだ変更できません/)).toBeNull()
  })

  it('ほかの種類に残った exclude_event_types は、設定を送るときに外す', async () => {
    const patches = serve([SCORE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Score')
    fireEvent.change(edit.getByLabelText('Score のしきい値'), { target: { value: '70' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([{ revision, config: { threshold: 70 } }]))
  })

  it('書き出したファイルを、設定を変えずに読み込める', () => {
    const file = buildAlertRulesExportPayload([alertRuleRowSchema.parse(BASELINE)])
    expect(alertRulesFileSchema.parse(JSON.parse(JSON.stringify(file))).rules[0]).toEqual({
      name: 'Usual', rule_type: 'baseline_unusual', is_enabled: true, alert_level: 'error', config: BASELINE.config,
    })
  })
})
