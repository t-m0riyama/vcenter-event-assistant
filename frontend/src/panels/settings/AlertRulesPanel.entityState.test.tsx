/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { alertRuleRowSchema, alertRulesFileSchema, buildAlertRulesExportPayload } from '../../api/schemas'
import { AlertRulesPanel } from './AlertRulesPanel'

const revision = '81d535f3-9d2b-4050-a276-284566833a48'
const nextRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'
const STATE = {
  id: 8, name: 'State', rule_type: 'entity_state', is_enabled: true, alert_level: 'error',
  config: { conditions: ['time_skew', 'mount_inaccessible', 'future_condition'], capture_evidence: true },
  created_at: '2026-10-01T00:00:00Z', revision,
}
const SCORE = { ...STATE, id: 9, name: 'Score', rule_type: 'event_score', config: { threshold: 60, conditions: ['x'] } }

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

describe('状態のアラートの最小の画面（Issue #576 の PR C1b）', () => {
  it('一覧に種類と条件を出し、知らない条件は ID のまま出す', async () => {
    serve([STATE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary } = await openRow('State')
    expect(summary).toHaveAccessibleName('State、エラー、ホストの状態、有効、材料を保存')
    expect(summary).toHaveTextContent('ホストの時刻のずれ、届かないマウント、future_condition')
  })

  it('期限の条件の名前を出し、名前を変えても日数を消さない', async () => {
    const config = { conditions: ['host_certificate', 'vcenter_certificate', 'license'], expiry_days: 14 }
    const patches = serve([{ ...STATE, config }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow('State')
    expect(summary).toHaveTextContent('ホストの証明書の期限、vCenter の証明書の期限、ライセンスの期限')
    fireEvent.change(edit.getByLabelText('State のルール名'), { target: { value: 'State 2' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([{ revision, name: 'State 2' }]))
  })

  it('追加の選択肢には出さない', async () => {
    serve([STATE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const select = await screen.findByRole('combobox', { name: 'タイプ' })
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'イベントスコア', 'メトリクスしきい値', '障害パターン',
    ])
  })

  it('名前・レベル・有効だけを編集でき、保存で設定を送らない', async () => {
    const patches = serve([STATE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('State')
    expect(edit.queryByLabelText(/しきい値|再通知間隔|メトリクスキー|アラートの分け方/)).toBeNull()
    expect(edit.getAllByRole('checkbox')).toHaveLength(1)
    expect(edit.getByRole('button', { name: '保存' })).toBeDisabled()
    fireEvent.change(edit.getByLabelText('State のルール名'), { target: { value: 'State 2' } })
    fireEvent.change(edit.getByLabelText('State のアラートレベル'), { target: { value: 'critical' } })
    fireEvent.click(edit.getByLabelText('State を有効にする'))
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([
      { revision, name: 'State 2', alert_level: 'critical', is_enabled: false },
    ]))
    expect(await screen.findByLabelText('State 2、クリティカル、ホストの状態、無効、材料を保存'))
      .toHaveTextContent('ホストの時刻のずれ')
  })

  it('ほかの種類に残った conditions は、設定を送るときに外す', async () => {
    const patches = serve([SCORE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Score')
    fireEvent.change(edit.getByLabelText('Score のしきい値'), { target: { value: '70' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([{ revision, config: { threshold: 70 } }]))
  })

  it('ほかの種類に残った expiry_days も、設定を送るときに外す', async () => {
    const patches = serve([{ ...SCORE, config: { threshold: 60, expiry_days: 30 } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Score')
    fireEvent.change(edit.getByLabelText('Score のしきい値'), { target: { value: '70' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches()).toEqual([{ revision, config: { threshold: 70 } }]))
  })

  it('書き出したファイルを、設定を変えずに読み込める', () => {
    const config = { conditions: ['time_skew', 'mount_inaccessible'], capture_evidence: true }
    const file = buildAlertRulesExportPayload([alertRuleRowSchema.parse({ ...STATE, config })])
    expect(alertRulesFileSchema.parse(JSON.parse(JSON.stringify(file))).rules[0]).toEqual({
      name: 'State', rule_type: 'entity_state', is_enabled: true, alert_level: 'error', config,
    })
  })
})
