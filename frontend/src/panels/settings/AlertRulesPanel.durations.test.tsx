/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MUTATION_NETWORK_ERROR_MESSAGE } from '../../api'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { roleAtLeast } from '../../auth/roles'
import { AlertRulesPanel } from './AlertRulesPanel'

const revision = '81d535f3-9d2b-4050-a276-284566833a48'
const nextRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'
const RANGE = '0〜1440 の整数（分）で入力してください。'
const STORED = '保存されている値は使えないため、条件なしとして判定しています。空にするか、0〜1440 の整数（分）に直して保存してください。'
const RETENTION = 'for_minutes / resolve_minutes needs 1455 minutes of samples, longer than METRIC_RETENTION_DAYS (1)'
const LIMIT = 'メトリクスの保持期間（1 日）より長い計測が要るため、保存できません。1425 分以下にしてください。'
const METRIC = { metric_key: 'host.cpu.usage_pct', threshold: 90 }

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

function rule(config: Record<string, unknown>, patch: Record<string, unknown> = {}) {
  return {
    id: 8, name: 'CPU', rule_type: 'metric_threshold', is_enabled: true, alert_level: 'error', config,
    created_at: '2026-10-01T00:00:00Z', revision, ...patch,
  }
}

/** `reply` が応答を返せば、変更の要求の答えに使う。 */
function serve(initial: Record<string, unknown>[], reply?: () => Response | Promise<Response> | undefined) {
  let rules = initial
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
    if (url === '/api/event-patterns') return jsonResponse([])
    if (!init?.method || init.method === 'GET') return jsonResponse(rules)
    const answer = await reply?.()
    if (answer) return answer
    const body = JSON.parse(String(init.body))
    if (init.method === 'POST') {
      rules = [...rules, rule(body.config, { ...body, id: 1 })]
      return jsonResponse(rules[rules.length - 1], 201)
    }
    delete body.revision
    rules = rules.map((r) => (url.endsWith(`/${r.id}`) ? { ...r, ...body, revision: nextRevision } : r))
    return jsonResponse(rules.find((r) => url.endsWith(`/${r.id}`)))
  })
  vi.stubGlobal('fetch', fetchMock)
  return (method: string) => fetchMock.mock.calls
    .filter((c) => (c[1] as RequestInit | undefined)?.method === method)
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)))
}

async function openRow(name: RegExp) {
  const summary = await screen.findByLabelText(name)
  fireEvent.click(summary)
  return { summary, edit: within(summary.closest('li')!) }
}

const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } })

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('続いた時間の条件: 追加（Issue #576 の A2）', () => {
  async function fillMetric() {
    change(await screen.findByLabelText('ルール名', { selector: 'form input' }), 'CPU')
    change(screen.getByLabelText('タイプ'), 'metric_threshold')
    change(screen.getByLabelText('しきい値'), '90')
  }
  const newName = () => screen.getByLabelText('ルール名', { selector: 'form input' })
  const add = () => fireEvent.click(screen.getByRole('button', { name: '追加' }))

  it('メトリクスのときだけ欄を出し、入れた時間を数で送って一覧に出す', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await screen.findByLabelText('ルール名')
    expect(screen.queryByLabelText('発火までの時間（分）')).not.toBeInTheDocument()
    await fillMetric()
    const forField = screen.getByLabelText('発火までの時間（分）')
    expect(forField).toHaveValue('')
    expect(forField).toHaveAccessibleDescription(/しきい値以上がこの時間続いたら発火します。.*収集の間隔より短くは測れません。/)
    change(forField, '１０')
    change(screen.getByLabelText('解消までの時間（分）'), '5')
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ ...METRIC, for_minutes: 10, resolve_minutes: 5 })
    expect(await screen.findByLabelText('CPU、警告、メトリクスしきい値、有効'))
      .toHaveTextContent('host.cpu.usage_pct ≥ 90・10 分続いたら発火・しきい値未満が 5 分続いたら解消')
    // 次のルールに、前の時間の条件を引き継がない。
    expect(forField).toHaveValue('')
  })

  it.each(['', '0'])('%j は送らない（今までのルールと同じ設定にする）', async (value) => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    change(screen.getByLabelText('発火までの時間（分）'), value)
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual(METRIC)
  })

  it('入れた後にほかの種類へ切り替えたら送らず、誤った値でも止めない', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    change(screen.getByLabelText('発火までの時間（分）'), '1.5')
    change(screen.getByLabelText('タイプ'), 'event_score')
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ threshold: 90, cooldown_minutes: 10 })
  })

  it('誤りは送らずに欄へ結び付け、説明も読み上げに残す', async () => {
    const bodies = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    const field = screen.getByLabelText('解消までの時間（分）')
    change(field, '1441')
    add()
    expect(bodies('POST')).toHaveLength(0)
    expect(field).toHaveAttribute('aria-invalid', 'true')
    expect(field).toHaveFocus()
    expect(field).toHaveAccessibleDescription(new RegExp(`^${RANGE}.*しきい値未満がこの時間続いたら解消します。`))
    change(field, '10')
    expect(field).not.toHaveAttribute('aria-invalid')
  })

  it('保持期間の 422 は、長いほうの欄に日本語で出す', async () => {
    const onError = vi.fn()
    serve([], () => jsonResponse({ detail: RETENTION }, 422))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    const field = screen.getByLabelText('発火までの時間（分）')
    change(field, '1440')
    add()
    await waitFor(() => expect(field).toHaveAccessibleDescription(new RegExp(`^${LIMIT}`)))
    expect(field).toHaveFocus()
    expect(onError).not.toHaveBeenCalledWith(expect.stringMatching(/./))
  })

  it('応答を待つ間に値を変えたら、古い値の理由を欄に付けず、上の帯に出す', async () => {
    let release: (response: Response) => void = () => {}
    const onError = vi.fn()
    serve([], () => new Promise<Response>((resolve) => { release = resolve }))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    const field = screen.getByLabelText('発火までの時間（分）')
    change(field, '1440')
    add()
    await act(async () => { await Promise.resolve() })
    change(field, '20')
    await act(async () => { release(jsonResponse({ detail: RETENTION }, 422)) })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(`発火までの時間（分）: ${LIMIT}`))
    expect(field).not.toHaveAttribute('aria-invalid')
  })

  it('応答を待つ間に種類を切り替えたら、見えない欄に理由を付けず、上の帯に出す', async () => {
    let release: (response: Response) => void = () => {}
    const onError = vi.fn()
    serve([], () => new Promise<Response>((resolve) => { release = resolve }))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    change(screen.getByLabelText('発火までの時間（分）'), '1440')
    add()
    await act(async () => { await Promise.resolve() })
    change(screen.getByLabelText('タイプ'), 'event_score')
    await act(async () => { release(jsonResponse({ detail: RETENTION }, 422)) })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(`発火までの時間（分）: ${LIMIT}`))
  })

  it('種類を切り替えて戻すと、前の時間の理由を残さない', async () => {
    serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    change(screen.getByLabelText('発火までの時間（分）'), '1.5')
    add()
    expect(screen.getByLabelText('発火までの時間（分）')).toHaveAttribute('aria-invalid', 'true')
    change(screen.getByLabelText('タイプ'), 'event_score')
    change(screen.getByLabelText('タイプ'), 'metric_threshold')
    expect(screen.getByLabelText('発火までの時間（分）')).not.toHaveAttribute('aria-invalid')
  })

  it('422 が届いたときにフォームの外を操作していたら、フォーカスを奪わずに上の帯でも知らせる', async () => {
    let release: (response: Response) => void = () => {}
    const onError = vi.fn()
    serve([rule({ pattern_ids: [], cooldown_minutes: 10 }, { name: 'Other', rule_type: 'event_pattern' })], () => new Promise<Response>((resolve) => { release = resolve }))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    const field = screen.getByLabelText('発火までの時間（分）')
    change(field, '1440')
    add()
    await act(async () => { await Promise.resolve() })
    const { edit } = await openRow(/^Other、/)
    const other = edit.getByLabelText('Other のルール名')
    other.focus()
    await act(async () => { release(jsonResponse({ detail: RETENTION }, 422)) })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(`発火までの時間（分）: ${LIMIT}`))
    expect(other).toHaveFocus()
    expect(field).toHaveAttribute('aria-invalid', 'true')
  })

  it('サブタブを隠していて欄へ移れないときは、上の帯でも知らせる', async () => {
    const onError = vi.fn()
    serve([], () => jsonResponse({ detail: RETENTION }, 422))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    const field = screen.getByLabelText('発火までの時間（分）')
    change(field, '1440')
    // 表示されていない欄の focus() は、ブラウザでは何もしない。
    field.focus = () => {}
    add()
    await waitFor(() => expect(onError).toHaveBeenCalledWith(`発火までの時間（分）: ${LIMIT}`))
    expect(field).toHaveAttribute('aria-invalid', 'true')
  })

  it('送信中はボタンを無効にして知らせ、待つ間に打った値は成功しても消さない', async () => {
    let release: (response: Response | undefined) => void = () => {}
    serve([], () => new Promise<Response | undefined>((resolve) => { release = resolve }) as Promise<Response>)
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    add()
    await act(async () => { await Promise.resolve() })
    expect(screen.getByRole('button', { name: '追加中…' })).toBeDisabled()
    expect(screen.getByText('アラートルールを追加しています…')).toHaveAttribute('aria-live', 'polite')
    change(newName(), '次のルール')
    change(screen.getByLabelText('解消までの時間（分）', { selector: 'form input' }), '7')
    await act(async () => { release(undefined) })
    await waitFor(() => expect(screen.getByRole('button', { name: '追加' })).toBeEnabled())
    expect(newName()).toHaveValue('次のルール')
    expect(screen.getByLabelText('解消までの時間（分）', { selector: 'form input' })).toHaveValue('7')
    expect(screen.queryByText('アラートルールを追加しています…')).not.toBeInTheDocument()
  })

  it('時間切れでは、反映されたかわからないことを知らせ、ボタンを戻す', async () => {
    const controller = new AbortController()
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(controller.signal)
    const onError = vi.fn()
    serve([], () => new Promise<Response>((_, reject) => {
      controller.signal.addEventListener('abort', () => reject(controller.signal.reason as Error))
    }))
    render(<AlertRulesPanel onError={onError} />)
    await fillMetric()
    add()
    await act(async () => { await Promise.resolve() })
    expect(timeout).toHaveBeenCalledWith(30_000)
    await act(async () => { controller.abort(new DOMException('signal timed out', 'TimeoutError')) })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(MUTATION_NETWORK_ERROR_MESSAGE))
    expect(screen.getByRole('button', { name: '追加' })).toBeEnabled()
    expect(screen.getByLabelText('ルール名')).toHaveValue('CPU')
  })

  it('送信中の二度押しでは 1 回だけ送り、失敗の後はもう一度送れる', async () => {
    let release: (response: Response) => void = () => {}
    const bodies = serve([], () => new Promise<Response>((resolve) => { release = resolve }))
    render(<AlertRulesPanel onError={vi.fn()} />)
    await fillMetric()
    add()
    fireEvent.submit(screen.getByLabelText('ルール名').closest('form')!)
    await act(async () => { await Promise.resolve() })
    expect(bodies('POST')).toHaveLength(1)
    await act(async () => { release(jsonResponse({ detail: 'x' }, 409)) })
    add()
    await waitFor(() => expect(bodies('POST')).toHaveLength(2))
  })
})

describe('続いた時間の条件: 編集', () => {
  const save = (edit: ReturnType<typeof within>) => edit.getByRole('button', { name: '保存' })

  it('条件の無いルールは今までどおりで、入れて保存すると残り、空にするとキーを消す', async () => {
    const bodies = serve([rule({ ...METRIC, future_key: 1 })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow(/^CPU、/)
    expect(summary).not.toHaveTextContent('続いたら')
    const field = edit.getByLabelText('CPU の発火までの時間（分）')
    // 0 は空と同じなので、変更としない。
    change(field, '0')
    expect(field).toHaveValue('0')
    expect(save(edit)).toBeDisabled()
    change(field, '10')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0]).toEqual({ revision, config: { ...METRIC, future_key: 1, for_minutes: 10 } })
    await waitFor(() => expect(summary).toHaveTextContent('10 分続いたら発火'))
    expect(field).toHaveValue('10')

    change(field, '')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1].config).toEqual({ ...METRIC, future_key: 1 })
  })

  it('ほかの項目だけを変えても、保存されている時間を残す', async () => {
    const bodies = serve([rule({ ...METRIC, for_minutes: 10, resolve_minutes: 0 })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow(/^CPU、/)
    change(edit.getByLabelText('CPU のしきい値'), '80')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ ...METRIC, threshold: 80, for_minutes: 10, resolve_minutes: 0 })
  })

  it('前の版の使えない値を欄に出し、空にして保存すると外せる', async () => {
    const bodies = serve([rule({ ...METRIC, for_minutes: '10' })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow(/^CPU、/)
    expect(summary).toHaveTextContent('時間の条件に使えない値あり')
    const field = edit.getByLabelText('CPU の発火までの時間（分）')
    expect(field).toHaveValue('"10"')
    expect(field).toHaveAccessibleDescription(new RegExp(`^${STORED.replace(/[()]/g, '\\$&')}`))
    change(field, '')
    expect(field).not.toHaveAttribute('aria-invalid')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual(METRIC)
    await waitFor(() => expect(summary).not.toHaveTextContent('使えない値'))
  })

  it('使えない値が残ったまましきい値を変えたら、送らずに欄へ移る。名前だけの変更は止めない', async () => {
    const bodies = serve([rule({ ...METRIC, resolve_minutes: null })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow(/^CPU、/)
    change(edit.getByLabelText('CPU のしきい値'), '80')
    fireEvent.click(save(edit))
    expect(edit.getByLabelText('CPU の解消までの時間（分）')).toHaveFocus()
    expect(bodies('PATCH')).toHaveLength(0)
    change(edit.getByLabelText('CPU のしきい値'), '90')
    change(edit.getByLabelText('CPU のルール名'), 'CPU 2')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toEqual([{ revision, name: 'CPU 2' }]))
  })

  it.each([
    ['event_score', { threshold: 60, cooldown_minutes: 10 }],
    ['event_pattern', { pattern_ids: [], cooldown_minutes: 10 }],
  ])('%s のルールには欄を出さず、残っていた時間のキーは設定を保存するときに外す', async (rule_type, config) => {
    const bodies = serve([rule({ ...config, for_minutes: 10, resolve_minutes: 'x', future_key: 1 }, { rule_type })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow(/^CPU、/)
    expect(edit.queryByLabelText(/までの時間/)).not.toBeInTheDocument()
    change(edit.getByLabelText(/CPU の再通知間隔/), '20')
    fireEvent.click(save(edit))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ ...config, cooldown_minutes: 20, future_key: 1 })
  })

  it('使えない値が残ったまま材料の保存だけを変えたときも、送らずに欄へ移る', async () => {
    const bodies = serve([rule({ ...METRIC, for_minutes: '10' })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow(/^CPU、/)
    fireEvent.click(edit.getByRole('checkbox', { name: /材料を保存する/ }))
    fireEvent.click(save(edit))
    expect(edit.getByLabelText('CPU の発火までの時間（分）')).toHaveFocus()
    expect(bodies('PATCH')).toHaveLength(0)
  })

  it('保持期間の 422 を欄に出し、値を直すと消える', async () => {
    const onError = vi.fn()
    serve([rule({ ...METRIC, for_minutes: 10 })], () => jsonResponse({ detail: RETENTION }, 422))
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow(/^CPU、/)
    const field = edit.getByLabelText('CPU の解消までの時間（分）')
    change(field, '1440')
    fireEvent.click(save(edit))
    await waitFor(() => expect(field).toHaveAccessibleDescription(new RegExp(`^${LIMIT}`)))
    expect(field).toHaveFocus()
    expect(field).toHaveValue('1440')
    expect(edit.getByLabelText('CPU の発火までの時間（分）')).not.toHaveAttribute('aria-invalid')
    expect(onError).not.toHaveBeenCalledWith(expect.stringMatching(/./))
    change(field, '1000')
    expect(field).not.toHaveAttribute('aria-invalid')
  })

  it('同じ値で保存し直して通ったら、前の 422 の理由を残さない', async () => {
    let failing = true
    serve([rule(METRIC)], () => (failing ? jsonResponse({ detail: RETENTION }, 422) : undefined))
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow(/^CPU、/)
    const field = edit.getByLabelText('CPU の発火までの時間（分）')
    change(field, '1440')
    fireEvent.click(save(edit))
    await waitFor(() => expect(field).toHaveAttribute('aria-invalid', 'true'))
    failing = false
    fireEvent.click(save(edit))
    await waitFor(() => expect(summary).toHaveTextContent('1440 分続いたら発火'))
    expect(field).not.toHaveAttribute('aria-invalid')
  })

  it('422 が届いたときにほかの欄を操作していたら、フォーカスを奪わずに上の帯でも知らせる', async () => {
    let release: (response: Response) => void = () => {}
    const onError = vi.fn()
    serve([rule(METRIC)], () => new Promise<Response>((resolve) => { release = resolve }))
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow(/^CPU、/)
    const field = edit.getByLabelText('CPU の発火までの時間（分）')
    change(field, '1440')
    fireEvent.click(save(edit))
    const other = screen.getByLabelText('タイプ')
    other.focus()
    await act(async () => { release(jsonResponse({ detail: RETENTION }, 422)) })
    await waitFor(() => expect(onError).toHaveBeenCalledWith(`CPU の発火までの時間（分）: ${LIMIT}`))
    expect(other).toHaveFocus()
    expect(field).toHaveAttribute('aria-invalid', 'true')
  })

  it('viewer には読み取り専用で出し、直し方は書かない', async () => {
    serve([rule({ ...METRIC, for_minutes: 10, resolve_minutes: '5' })])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} />
      </AuthContext.Provider>,
    )
    const { edit } = await openRow(/^CPU、/)
    expect(edit.getByLabelText('CPU の発火までの時間（分）')).toHaveValue('10')
    expect(edit.getByLabelText('CPU の発火までの時間（分）')).toHaveAttribute('readonly')
    expect(edit.getByText('保存されている値は使えないため、条件なしとして判定しています。')).toBeInTheDocument()
  })
})

describe('保存済みの使えない key_by（Issue #576 の PR B2b）', () => {
  it.each([
    ['metric_threshold', { ...METRIC, key_by: 'entity' }, METRIC],
    ['event_pattern', { pattern_ids: [], cooldown_minutes: 10, key_by: 'event_type' }, { pattern_ids: [] }],
    ['event_score', { threshold: 60, key_by: 'host' }, { threshold: 60 }],
    ['event_score', { threshold: 60, key_by: null }, { threshold: 60 }],
    ['event_score', { threshold: 60, key_by: ['entity'] }, { threshold: 60 }],
    // 使える値は残す
    ['event_score', { threshold: 60, key_by: 'entity' }, { threshold: 60, key_by: 'entity' }],
    ['event_score', { threshold: 60, key_by: 'event_type' }, { threshold: 60, key_by: 'event_type' }],
  ])('%s の %j は、設定を保存するときに使えない値だけを外す', async (rule_type, config, kept) => {
    const bodies = serve([rule(config, { rule_type })])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow(/^CPU、/)
    const metric = rule_type === 'metric_threshold'
    change(edit.getByLabelText(metric ? 'CPU のしきい値' : /再通知間隔/), '80')
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ ...kept, ...(metric ? { threshold: 80 } : { cooldown_minutes: 80 }) })
  })
})
