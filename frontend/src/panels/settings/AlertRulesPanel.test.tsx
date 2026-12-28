/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MUTATION_NETWORK_ERROR_MESSAGE } from '../../api'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { roleAtLeast } from '../../auth/roles'
import { AlertRulesPanel } from './AlertRulesPanel'

function jsonResponse(data: unknown, status = 200, headers?: Record<string, string>): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  })
}

describe('AlertRulesPanel metric_threshold create', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('新規メトリクスルールの POST に host.cpu.usage_pct が含まれる', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(
        jsonResponse(
          {
            id: 1,
            name: 'CPU rule',
            rule_type: 'metric_threshold',
            is_enabled: true,
            alert_level: 'warning',
            config: { metric_key: 'host.cpu.usage_pct', threshold: 90 },
          },
          201,
        ),
      )
      .mockResolvedValueOnce(jsonResponse([]))
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/api/alerts/rules', expect.any(Object))
    })

    fireEvent.change(screen.getByLabelText('ルール名'), { target: { value: 'CPU rule' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'metric_threshold' } })

    const metricInput = screen.getByLabelText('メトリクスキー') as HTMLInputElement
    expect(metricInput.value).toBe('host.cpu.usage_pct')

    fireEvent.change(screen.getByLabelText('しきい値'), { target: { value: '90' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))

    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        (c) => c[0] === '/api/alerts/rules' && (c[1] as RequestInit)?.method === 'POST',
      )
      expect(postCall).toBeDefined()
      const body = JSON.parse(String((postCall![1] as RequestInit).body))
      expect(body.config.metric_key).toBe('host.cpu.usage_pct')
    })
  })

  it('入力に誤りがあれば送らず、欄の直下に日本語の理由を出す（ブラウザ標準の検証は使わない）', async () => {
    const fetchMock = vi.fn(async () => jsonResponse([]))
    vi.stubGlobal('fetch', fetchMock)
    render(<AlertRulesPanel onError={vi.fn()} />)
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())

    const name = screen.getByLabelText('ルール名')
    expect(name.closest('form')).toHaveAttribute('novalidate')
    fireEvent.change(screen.getByLabelText('しきい値'), { target: { value: '150' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))

    const posted = () => fetchMock.mock.calls.some((c) => (c as unknown[])[1] && ((c as unknown[])[1] as RequestInit).method === 'POST')
    expect(posted()).toBe(false)
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveAccessibleDescription('ルール名を入力してください。')
    expect(name).toHaveFocus()
    expect(screen.getByLabelText('しきい値')).toHaveAccessibleDescription('スコアのしきい値は 0〜100 で入力してください。')

    // 種別を変えても、種別に関係しないルール名の理由は残る。障害パターンでは再通知間隔を確かめる
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    expect(screen.getByText('ルール名を入力してください。')).toBeInTheDocument()
    fireEvent.change(name, { target: { value: 'Pattern rule' } })
    fireEvent.change(screen.getByLabelText('再通知間隔（分）'), { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    expect(posted()).toBe(false)
    expect(screen.getByLabelText('再通知間隔（分）')).toHaveAccessibleDescription(
      '再通知間隔は 1 以上の整数（分）で入力してください。',
    )
  })
})

describe('AlertRulesPanel list', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  const initialRevision = '81d535f3-9d2b-4050-a276-284566833a48'
  const recentRevision = '24cc5d8e-b239-4250-80fb-e6478ff2c8bc'

  const rule = {
    id: 7,
    name: 'High score',
    rule_type: 'event_score',
    is_enabled: true,
    alert_level: 'critical',
    config: { threshold: 80, cooldown_minutes: 30 },
    created_at: '2026-10-01T00:00:00Z',
    revision: initialRevision,
  }

  it('折りたたんだ行にレベル・タイプ・条件を出し、展開して変えた内容を 1 回の PATCH で保存する', async () => {
    let current = rule
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'PATCH') {
        current = { ...current, ...JSON.parse(String(init.body)), revision: recentRevision }
        return jsonResponse(current)
      }
      return jsonResponse([current])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    const summary = await screen.findByLabelText(/^High score、クリティカル、イベントスコア、有効$/)
    expect(summary).toHaveTextContent('スコア 80 以上')
    fireEvent.click(summary)

    expect(screen.getByLabelText(
      'High score の再通知間隔（分）。同じイベント種別が続く場合でも、メールはおおよそこの間隔で1通まで',
    )).toHaveValue(30)
    const save = screen.getByRole('button', { name: '保存' })
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByLabelText('High score のアラートレベル'), { target: { value: 'warning' } })
    fireEvent.click(screen.getByLabelText('High score を有効にする'))
    expect(save).toBeEnabled()
    fireEvent.click(save)

    await waitFor(() => {
      const patch = fetchMock.mock.calls.find((c) => (c[1] as RequestInit)?.method === 'PATCH')
      expect(patch?.[0]).toBe('/api/alerts/rules/7')
      const body = JSON.parse(String((patch![1] as RequestInit).body))
      expect(body).toEqual({ revision: initialRevision, alert_level: 'warning', is_enabled: false })
    })
    expect(fetchMock.mock.calls.filter((c) => (c[1] as RequestInit)?.method === 'PATCH')).toHaveLength(1)
    await screen.findByLabelText(/^High score、警告、イベントスコア、無効$/)
  })

  it('編集中に一覧を読み直しても、変えていない項目はサーバの新しい値を出し、保存でも戻さない', async () => {
    let other = { ...rule, id: 8, name: 'Other', alert_level: 'warning' }
    let first = rule
    const patches: { url: string; body: unknown }[] = []
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push({ url, body })
        if (url.endsWith('/7')) {
          first = { ...first, ...body, revision: '2c888af0-4179-4844-9349-0033b26efa32' }
          return jsonResponse(first)
        }
        // 別の利用者やインポートで、id 7 のレベルと有効が変わったことにする
        first = { ...first, alert_level: 'error', is_enabled: false, revision: recentRevision }
        other = { ...other, ...body, revision: recentRevision }
        return jsonResponse(other)
      }
      return jsonResponse([first, other])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    // id 7 の名前だけを変えて、保存しないまま
    fireEvent.click(await screen.findByLabelText(/^High score、/))
    fireEvent.change(screen.getByLabelText('High score のルール名'), { target: { value: 'High score 2' } })
    // 別のルールを保存して、一覧を読み直させる
    fireEvent.click(screen.getByLabelText(/^Other、/))
    fireEvent.change(screen.getByLabelText('Other のしきい値'), { target: { value: '70' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[1])
    const refreshedRow = (await screen.findByLabelText(/^High score、エラー、イベントスコア、無効$/)).closest('li')!

    // 読み直した値が出て、編集した名前は残る
    expect(screen.getByLabelText('High score のアラートレベル')).toHaveValue('error')
    expect(screen.getByLabelText('High score を有効にする')).not.toBeChecked()
    expect(screen.getByLabelText('High score のルール名')).toHaveValue('High score 2')

    const save = within(refreshedRow).getByRole('button', { name: '保存' })
    await waitFor(() => expect(save).toBeEnabled())
    fireEvent.click(save)
    await waitFor(() => expect(patches).toHaveLength(2))
    expect(patches[1]).toEqual({ url: '/api/alerts/rules/7', body: { revision: recentRevision, name: 'High score 2' } })
  })

  it('削除したルールの id が使い回されても、消したルールの編集を新しいルールに重ねない', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    let list: (typeof rule)[] = [rule]
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'DELETE') {
        // 削除の後、別のルールが同じ id 7 で作られたことにする
        list = [{ ...rule, name: 'New rule', alert_level: 'warning', created_at: '2026-10-10T00:00:00Z' }]
        return new Response(null, { status: 204 })
      }
      return jsonResponse(list)
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    fireEvent.click(await screen.findByLabelText(/^High score、/))
    fireEvent.change(screen.getByLabelText('High score のルール名'), { target: { value: 'Edited' } })
    fireEvent.change(screen.getByLabelText('High score のアラートレベル'), { target: { value: 'error' } })
    fireEvent.click(screen.getByRole('button', { name: '削除' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'アラートルールの削除' })
    expect(dialog).toHaveTextContent('アラートルール「High score」を削除しますか？')
    expect(dialog).toHaveTextContent('このルールで発火中のアラート、通知履歴、待機中の通知も削除されます。')
    fireEvent.click(within(dialog).getByRole('button', { name: '削除する' }))

    fireEvent.click(await screen.findByLabelText(/^New rule、警告、/))
    expect(screen.getByLabelText('New rule のルール名')).toHaveValue('New rule')
    expect(screen.getByLabelText('New rule のアラートレベル')).toHaveValue('warning')
    expect(screen.getByRole('button', { name: '保存' })).toBeDisabled()
  })

  it('元の値に戻した項目は下書きに残さず、後で読み直した新しい値を上書きしない', async () => {
    let other = { ...rule, id: 8, name: 'Other', alert_level: 'warning' }
    let first = rule
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'PATCH') {
        first = { ...first, alert_level: 'error', revision: recentRevision }
        other = { ...other, ...JSON.parse(String(init.body)), revision: recentRevision }
        return jsonResponse(other)
      }
      return jsonResponse([first, other])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    // id 7 のレベルを変えて、元のクリティカルに戻す
    fireEvent.click(await screen.findByLabelText(/^High score、/))
    const level = screen.getByLabelText('High score のアラートレベル')
    fireEvent.change(level, { target: { value: 'warning' } })
    fireEvent.change(level, { target: { value: 'critical' } })
    // 別のルールを保存して読み直させる（その間に id 7 のレベルがエラーに変わる）
    fireEvent.click(screen.getByLabelText(/^Other、/))
    fireEvent.change(screen.getByLabelText('Other のしきい値'), { target: { value: '70' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[1])
    await screen.findByLabelText(/^High score、エラー、/)

    expect(screen.getByLabelText('High score のアラートレベル')).toHaveValue('error')
    expect(screen.getAllByRole('button', { name: '保存' })[0]).toBeDisabled()
  })

  it('変えた項目が編集中にサーバでも変わったら、知らせて保存を止め、破棄して読み直せる', async () => {
    let other = { ...rule, id: 8, name: 'Other', alert_level: 'warning' }
    let first = rule
    const patches: unknown[] = []
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push(body)
        // 同じ時期に、id 7 のレベルがほかの操作でエラーに変わる
        first = { ...first, alert_level: 'error', revision: recentRevision }
        other = { ...other, ...body, revision: recentRevision }
        return jsonResponse(other)
      }
      return jsonResponse([first, other])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<AlertRulesPanel onError={vi.fn()} />)

    fireEvent.click(await screen.findByLabelText(/^High score、/))
    fireEvent.change(screen.getByLabelText('High score のアラートレベル'), { target: { value: 'warning' } })
    fireEvent.click(screen.getByLabelText(/^Other、/))
    fireEvent.change(screen.getByLabelText('Other のしきい値'), { target: { value: '70' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[1])

    await screen.findByLabelText(/^High score、エラー、イベントスコア、有効、ほかの操作で変更あり$/)
    expect(screen.getByRole('alert')).toHaveTextContent('上書きを防ぐため保存できません')
    // 利用者の値はそのまま見えるが、保存はできない
    expect(screen.getByLabelText('High score のアラートレベル')).toHaveValue('warning')
    expect(screen.getAllByRole('button', { name: '保存' })[0]).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '編集を破棄して読み直す' }))
    await waitFor(() => expect(screen.getByLabelText('High score のアラートレベル')).toHaveValue('error'))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(patches).toHaveLength(1)
  })

  it('版不一致で保存を止め、読み直しに失敗しても下書きを保持し、新しい版で再編集できる', async () => {
    const onError = vi.fn()
    const patches: unknown[] = []
    let listRequests = 0
    let current = rule
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (url === '/api/alerts/webhooks') return jsonResponse([])
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push(body)
        if (patches.length === 1) {
          current = { ...rule, alert_level: 'error', revision: recentRevision }
          return jsonResponse({ detail: 'Alert rule has changed' }, 409, { 'X-VEA-Error-Code': 'alert_rule_stale' })
        }
        current = { ...current, ...body, revision: '2c888af0-4179-4844-9349-0033b26efa32' }
        return jsonResponse(current)
      }
      listRequests++
      if (listRequests === 2) return jsonResponse({ detail: 'offline' }, 500)
      return jsonResponse([current])
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<AlertRulesPanel onError={onError} />)

    fireEvent.click(await screen.findByLabelText(/^High score、/))
    const name = screen.getByLabelText('High score のルール名')
    fireEvent.change(name, { target: { value: 'My draft' } })
    const save = screen.getByRole('button', { name: '保存' })
    fireEvent.click(save)
    expect(save).toBeDisabled()
    fireEvent.click(save)
    const reload = await screen.findByRole('button', { name: '編集を破棄して読み直す' })
    expect(name).toHaveValue('My draft')
    expect(patches).toEqual([{ revision: initialRevision, name: 'My draft' }])

    fireEvent.click(reload)
    await waitFor(() => expect(reload).toBeEnabled())
    expect(name).toHaveValue('My draft')
    expect(save).toBeDisabled()
    expect(onError).toHaveBeenLastCalledWith(expect.any(String))

    fireEvent.click(reload)
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(name).toHaveValue('High score')
    expect(screen.getByLabelText('High score のアラートレベル')).toHaveValue('error')
    fireEvent.change(name, { target: { value: 'New edit' } })
    fireEvent.click(save)
    await screen.findByLabelText(/^New edit、エラー、/)
    expect(patches[1]).toEqual({ revision: recentRevision, name: 'New edit' })
  })

  it('名前重複の 409 では名前を直して再保存できる', async () => {
    const onError = vi.fn()
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'PATCH') {
        return jsonResponse({ detail: 'Alert rule with this name already exists' }, 409)
      }
      return jsonResponse([rule])
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<AlertRulesPanel onError={onError} />)

    fireEvent.click(await screen.findByLabelText(/^High score、/))
    const name = screen.getByLabelText('High score のルール名')
    fireEvent.change(name, { target: { value: 'Duplicate' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(onError).toHaveBeenCalledWith('Alert rule with this name already exists'))
    expect(name).toHaveValue('Duplicate')
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '編集を破棄して読み直す' })).not.toBeInTheDocument()
  })

  it('保存直後の一覧取得に失敗しても、古い応答で巻き戻らず次の版で保存できる', async () => {
    const onError = vi.fn()
    const patches: unknown[] = []
    let current = rule
    const other = { ...rule, id: 8, name: 'Other' }
    let reads = 0
    let finishOldRead!: (response: Response) => void
    const oldRead = new Promise<Response>((resolve) => { finishOldRead = resolve })
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (init?.method === 'POST') return jsonResponse(other, 201)
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push(body)
        const revision = patches.length === 1 ? recentRevision : '2c888af0-4179-4844-9349-0033b26efa32'
        current = { ...current, ...body, revision }
        return jsonResponse(current)
      }
      reads++
      if (reads === 2) return oldRead
      if (reads === 3) return jsonResponse({ detail: 'offline' }, 500)
      return jsonResponse(reads === 1 ? [current] : [current, other])
    }))
    render(<AlertRulesPanel onError={onError} />)

    fireEvent.click(await screen.findByLabelText(/^High score、/))
    fireEvent.change(screen.getByRole('textbox', { name: 'ルール名' }), { target: { value: 'Other' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(reads).toBe(2))

    fireEvent.change(screen.getByLabelText('High score のルール名'), { target: { value: 'Renamed' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(onError).toHaveBeenLastCalledWith(expect.stringMatching(/リクエストに失敗/)))
    await act(async () => finishOldRead(jsonResponse([rule, other])))

    expect(screen.getByLabelText('Renamed のルール名')).toHaveValue('Renamed')
    expect(screen.getByLabelText(/^Other、/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Renamed のしきい値'), { target: { value: '90' } })
    const renamedRow = screen.getByLabelText(/^Renamed、/).closest('li')!
    fireEvent.click(within(renamedRow).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(patches).toEqual([
      { revision: initialRevision, name: 'Renamed' },
      { revision: recentRevision, config: { threshold: 90, cooldown_minutes: 30 } },
    ]))
    expect(screen.queryByRole('button', { name: '編集を破棄して読み直す' })).not.toBeInTheDocument()
  })
})

it('障害パターンを複数選択して作り、一覧の行でパターンと再通知間隔を編集する', async () => {
  const revision = '81d535f3-9d2b-4050-a276-284566833a48'
  let rules: Record<string, unknown>[] = []
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
    if (url === '/api/event-patterns') {
      return jsonResponse([
        { id: 'apd-timeout', title: 'APD のタイムアウト' },
        { id: 'ha-failover', title: 'HA によるフェイルオーバー' },
      ].map((pattern) => ({
        ...pattern, description: '', level: 'error', kind: 'sequence',
        steps: [{ event_types: ['E'] }], within_minutes: 30, min_count: null,
      })))
    }
    if (init?.method === 'POST') {
      rules = [{
        ...JSON.parse(String(init.body)), id: 1, is_enabled: true,
        created_at: '2026-10-01T00:00:00Z', revision,
      }]
      return jsonResponse(rules[0], 201)
    }
    if (init?.method === 'PATCH') {
      rules = [{ ...rules[0], ...JSON.parse(String(init.body)) }]
      return jsonResponse(rules[0])
    }
    return jsonResponse(rules)
  })
  vi.stubGlobal('fetch', fetchMock)
  try {
    render(<AlertRulesPanel onError={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('ルール名'), { target: { value: 'Storage' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    fireEvent.click(await screen.findByRole('checkbox', { name: 'APD のタイムアウト' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'HA によるフェイルオーバー' }))
    fireEvent.change(screen.getByLabelText('再通知間隔（分）', { exact: true }), { target: { value: '12' } })
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    const row = await screen.findByLabelText('Storage、警告、障害パターン、有効')
    expect(rules[0].config).toEqual({ pattern_ids: ['apd-timeout', 'ha-failover'], cooldown_minutes: 12 })
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    const patterns = within(edit.getByRole('group', { name: 'Storage の対象のパターン' }))
    fireEvent.click(patterns.getByRole('checkbox', { name: 'HA によるフェイルオーバー' }))
    fireEvent.change(edit.getByLabelText(/Storage の再通知間隔/), { target: { value: '20' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => {
      expect(rules[0].config).toEqual({ pattern_ids: ['apd-timeout'], cooldown_minutes: 20 })
    })
  } finally {
    vi.unstubAllGlobals()
  }
})

describe('障害パターンの通知のまとめ方', () => {
  const revision = '81d535f3-9d2b-4050-a276-284566833a48'
  const HINT = 'まとめると、同じデバイス ID かクラスタの 2 台以上で検知したとき、そのまとまりの通知を 1 通にし、件名と本文にその名前とホストの台数を出します。通知するかどうかと時期は、ホストごとに通知するときと同じ判定で決まります。検知したホストが 1 台だけのときは、ホストごとの通知と同じです。'

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function serve(initial: Record<string, unknown>[]) {
    let rules = initial
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (url === '/api/event-patterns') return jsonResponse([])
      if (init?.method === 'POST') {
        rules = [{
          ...JSON.parse(String(init.body)), id: 1, is_enabled: true, created_at: '2026-12-09T00:00:00Z', revision,
        }]
        return jsonResponse(rules[0], 201)
      }
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        delete body.revision
        rules = [{ ...rules[0], ...body, revision: '24cc5d8e-b239-4250-80fb-e6478ff2c8bc' }]
        return jsonResponse(rules[0])
      }
      return jsonResponse(rules)
    })
    vi.stubGlobal('fetch', fetchMock)
    const bodies = (method: string) => fetchMock.mock.calls
      .filter((c) => (c[1] as RequestInit | undefined)?.method === method)
      .map((c) => JSON.parse(String((c[1] as RequestInit).body)))
    return { bodies }
  }

  it('追加では障害パターンのときだけ選べ、まとめたときだけ grouping を送る', async () => {
    const { bodies } = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('ルール名'), { target: { value: 'PDL' } })
    expect(screen.queryByLabelText('通知のまとめ方')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    const grouping = screen.getByLabelText('通知のまとめ方')
    expect(grouping).toHaveValue('host')
    expect(grouping).toHaveAccessibleDescription(HINT)
    // 説明は畳んでおき（編集行を伸ばさず、保存を画面の下へ押し出さない）、開けば読める。
    const more = screen.getByText('まとめ方の説明').closest('details')!
    expect(more).not.toHaveAttribute('open')
    expect(more).toHaveTextContent(HINT)
    expect(within(grouping).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'ホストごとに通知', '同じデバイス・同じクラスタのホストをまとめて通知',
    ])
    fireEvent.change(grouping, { target: { value: 'shared' } })
    // 種別を変えたら欄を隠し、まとめ方は送らない。
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_score' } })
    expect(screen.queryByLabelText('通知のまとめ方')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ threshold: 60, cooldown_minutes: 10 })
  })

  it('追加で「まとめて通知」を選ぶと grouping: shared を送り、一覧の条件に出す', async () => {
    const { bodies } = serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('ルール名'), { target: { value: 'PDL' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    // 選び直した値は、種別を行き来しても残る（送るのは障害パターンのときだけ）。
    fireEvent.change(screen.getByLabelText('通知のまとめ方'), { target: { value: 'shared' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_score' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    expect(screen.getByLabelText('通知のまとめ方')).toHaveValue('shared')
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ pattern_ids: [], cooldown_minutes: 10, grouping: 'shared' })
    const row = await screen.findByLabelText('PDL、警告、障害パターン、有効')
    expect(row).toHaveTextContent('すべてのパターン・まとめて通知')
  })

  it('grouping の無い既存のルールを開いて保存しても grouping を付けず、変えたときだけ送る', async () => {
    const stored = {
      id: 3, name: 'Storage', rule_type: 'event_pattern', is_enabled: true, alert_level: 'error',
      config: { pattern_ids: [], cooldown_minutes: 10 }, created_at: '2026-10-01T00:00:00Z', revision,
    }
    const { bodies } = serve([stored])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const row = await screen.findByLabelText('Storage、エラー、障害パターン、有効')
    expect(row).toHaveTextContent('すべてのパターン')
    expect(row).not.toHaveTextContent('まとめて通知')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    const grouping = edit.getByLabelText('Storage の通知のまとめ方')
    expect(grouping).toHaveValue('host')
    expect(grouping).toHaveAccessibleDescription(HINT)
    expect(edit.getByRole('button', { name: '保存' })).toBeDisabled()
    // 一度変えて戻すと、変更なしに戻る。
    fireEvent.change(grouping, { target: { value: 'shared' } })
    fireEvent.change(grouping, { target: { value: 'host' } })
    expect(edit.getByRole('button', { name: '保存' })).toBeDisabled()
    fireEvent.change(edit.getByLabelText(/Storage の再通知間隔/), { target: { value: '20' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0]).toEqual({ revision, config: { pattern_ids: [], cooldown_minutes: 20 } })

    const reopened = await screen.findByLabelText('Storage、エラー、障害パターン、有効')
    const again = within(reopened.closest('li')!)
    fireEvent.change(again.getByLabelText('Storage の通知のまとめ方'), { target: { value: 'shared' } })
    fireEvent.click(again.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1]).toEqual({
      revision: '24cc5d8e-b239-4250-80fb-e6478ff2c8bc',
      config: { pattern_ids: [], cooldown_minutes: 20, grouping: 'shared' },
    })
    await waitFor(() => expect(reopened).toHaveTextContent('すべてのパターン・まとめて通知'))
  })

  const SHARED_RULE = {
    id: 5, name: 'Grouped', rule_type: 'event_pattern', is_enabled: true, alert_level: 'error',
    config: { pattern_ids: ['pdl'], cooldown_minutes: 10, grouping: 'shared', future_key: { keep: true } },
    created_at: '2026-10-01T00:00:00Z', revision,
  }

  it('ホストごとに戻して保存すると grouping のキーを消し、知らないキーは残す', async () => {
    const { bodies } = serve([SHARED_RULE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const row = await screen.findByLabelText('Grouped、エラー、障害パターン、有効')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    fireEvent.change(edit.getByLabelText('Grouped の通知のまとめ方'), { target: { value: 'host' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    // 新規作成と同じく、ホストごとは設定に書かない（エクスポートに "host" が残らない）。
    expect(bodies('PATCH')[0]).toEqual({
      revision, config: { pattern_ids: ['pdl'], cooldown_minutes: 10, future_key: { keep: true } },
    })
  })

  it('まとめ方だけを変えて保存しても、知らないキーを残す', async () => {
    const { bodies } = serve([{ ...SHARED_RULE, config: { pattern_ids: [], cooldown_minutes: 10, future_key: 1 } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const row = await screen.findByLabelText('Grouped、エラー、障害パターン、有効')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    fireEvent.change(edit.getByLabelText('Grouped の通知のまとめ方'), { target: { value: 'shared' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({
      pattern_ids: [], cooldown_minutes: 10, future_key: 1, grouping: 'shared',
    })
  })

  it('viewer には選択を無効にして出す', async () => {
    serve([SHARED_RULE])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} />
      </AuthContext.Provider>,
    )
    const row = await screen.findByLabelText('Grouped、エラー、障害パターン、有効')
    fireEvent.click(row)
    const grouping = within(row.closest('li')!).getByLabelText('Grouped の通知のまとめ方')
    expect(grouping).toHaveValue('shared')
    expect(grouping).toBeDisabled()
    expect(screen.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
  })

  it('保存の 422 と通信の失敗は onError に出し、選んだまとめ方を残す', async () => {
    serve([SHARED_RULE])
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const row = await screen.findByLabelText('Grouped、エラー、障害パターン、有効')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    const grouping = edit.getByLabelText('Grouped の通知のまとめ方')
    fireEvent.change(grouping, { target: { value: 'host' } })

    const realFetch = globalThis.fetch as ReturnType<typeof vi.fn>
    realFetch.mockImplementationOnce(async () => jsonResponse(
      { detail: 'config.grouping must be one of: host, shared' }, 422,
    ))
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(onError).toHaveBeenCalledWith('config.grouping must be one of: host, shared'))
    expect(grouping).toHaveValue('host')

    realFetch.mockImplementationOnce(async () => { throw new TypeError('Failed to fetch') })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(onError).toHaveBeenCalledWith(MUTATION_NETWORK_ERROR_MESSAGE))
    expect(grouping).toHaveValue('host')
    expect(edit.getByRole('button', { name: '保存' })).toBeEnabled()
  })

  it('障害パターン以外のルールには欄を出さない', async () => {
    serve([{
      id: 4, name: 'Score', rule_type: 'event_score', is_enabled: true, alert_level: 'warning',
      config: { threshold: 60, cooldown_minutes: 10 }, created_at: '2026-10-01T00:00:00Z', revision,
    }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    fireEvent.click(await screen.findByLabelText('Score、警告、イベントスコア、有効'))
    expect(screen.queryByLabelText(/通知のまとめ方/)).not.toBeInTheDocument()
  })
})

describe('発火の時点の材料を保存する（Issue #577）', () => {
  const revision = '81d535f3-9d2b-4050-a276-284566833a48'
  const SETTINGS = {
    max_per_day: 50, max_per_key_per_day: 3, before_hours: 2, after_minutes: 30, retention_days: 90, result_retention_days: 0,
  }
  const EXPORT_NOTE = 'LLM には渡しませんが、調査資料の出力には入ります。'
  const PRIVACY = '保存したものはチャット（LLM）には渡しません。調査資料の出力（ZIP）には入ります。対象の名前や状態が含まれます。'
  const STOPPED = 'サーバーの設定（ALERT_EVIDENCE_MAX_PER_DAY=0）で、発火時の材料の保存はすべて止まっています。'
    + 'チェックを入れたルールでも、新しい発火の材料は保存しません（集めている途中の材料は最後まで集めます）。'
  const METRIC = {
    id: 8, name: 'CPU', rule_type: 'metric_threshold', is_enabled: true, alert_level: 'error',
    config: { metric_key: 'host.cpu.usage_pct', threshold: 90, capture_evidence: true, future_key: 1 },
    created_at: '2026-10-01T00:00:00Z', revision,
  }
  const PLAIN = {
    id: 9, name: 'Score', rule_type: 'event_score', is_enabled: true, alert_level: 'warning',
    config: { threshold: 60, cooldown_minutes: 10, capture_evidence: 'true' }, created_at: '2026-10-01T00:00:00Z', revision,
  }

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function serve(initial: Record<string, unknown>[], importResponse: unknown = { rules_count: 1 }) {
    let rules = initial
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/metrics/catalog') return jsonResponse({ metrics: [] })
      if (url === '/api/event-patterns') return jsonResponse([])
      if (url === '/api/alerts/rules/import') return jsonResponse(importResponse)
      if (init?.method === 'POST') {
        rules = [...rules, {
          ...JSON.parse(String(init.body)), id: 1, is_enabled: true, created_at: '2026-12-09T00:00:00Z', revision,
        }]
        return jsonResponse(rules[rules.length - 1], 201)
      }
      if (init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        delete body.revision
        // サーバーと同じく、capture_evidence の無い config では保存した true を保つ（config_update_value）。
        const current = rules.find((rule) => String(url).endsWith(`/${rule.id}`))
        if (body.config && !('capture_evidence' in body.config)
          && (current?.config as Record<string, unknown> | undefined)?.capture_evidence === true) {
          body.config = { ...body.config, capture_evidence: true }
        }
        rules = rules.map((rule) => (String(url).endsWith(`/${rule.id}`)
          ? { ...rule, ...body, revision: '24cc5d8e-b239-4250-80fb-e6478ff2c8bc' } : rule))
        return jsonResponse(rules.find((rule) => String(url).endsWith(`/${rule.id}`)))
      }
      return jsonResponse(rules)
    })
    vi.stubGlobal('fetch', fetchMock)
    const bodies = (method: string) => fetchMock.mock.calls
      .filter((c) => (c[1] as RequestInit | undefined)?.method === method && c[0] !== '/api/alerts/rules/import')
      .map((c) => JSON.parse(String((c[1] as RequestInit).body)))
    return { bodies }
  }

  it('追加では既定でオフで送らず、入れたときだけ capture_evidence: true を送る。説明は設定の数を使う', async () => {
    const { bodies } = serve([])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    fireEvent.change(await screen.findByPlaceholderText('例: 高負荷CPUアラート'), { target: { value: 'First' } })
    const check = screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' })
    expect(check).not.toBeChecked()
    // 説明は畳む。閉じていても読み上げる。イベントスコアはタイムラインだけ。
    expect(screen.getByText('保存するものの説明').closest('details')).not.toHaveAttribute('open')
    // 調査資料の出力に入ることは、畳んだ説明の外にも 1 行で出す。
    expect(screen.getByText(EXPORT_NOTE).closest('details')).toBeNull()
    expect(check).toHaveAccessibleDescription(
      `${EXPORT_NOTE} `
      + 'イベントスコアのルールでは、発火の 2 時間前から 30 分後までのタイムラインだけを保存します（対象で絞らず、すべての vCenter の分です）。'
      + '実行中のタスクや対象の状態は保存しませんが、発火ごとに 24 時間の上限を 1 件使います。'
      + '保存したものは 90 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。'
      + '保存は全体で 24 時間に 50 件まで、同じルールと対象で 24 時間に 3 件までです（超えた発火は保存しません）。'
      + PRIVACY,
    )
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(bodies('POST')).toHaveLength(1))
    expect(bodies('POST')[0].config).toEqual({ threshold: 60, cooldown_minutes: 10 })

    fireEvent.change(screen.getByPlaceholderText('例: 高負荷CPUアラート'), { target: { value: 'Second' } })
    fireEvent.change(screen.getByLabelText('タイプ'), { target: { value: 'metric_threshold' } })
    expect(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' })).toHaveAccessibleDescription(
      /^LLM には渡しませんが、調査資料の出力には入ります。 発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で発火の 2 時間前から 30 分後までのタイムラインを保存します。/,
    )
    fireEvent.click(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' }))
    fireEvent.click(screen.getByRole('button', { name: '追加' }))
    await waitFor(() => expect(bodies('POST')).toHaveLength(2))
    expect(bodies('POST')[1].config).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 60, capture_evidence: true })
    // 追加の後はオフに戻す。
    await waitFor(() => expect(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' })).not.toBeChecked())
  })

  it('一覧で保存するルールに印を付け、true そのものでない値には付けない', async () => {
    serve([METRIC, PLAIN])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    const row = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存')
    expect(row).toHaveTextContent('材料を保存')
    const plain = screen.getByLabelText('Score、警告、イベントスコア、有効')
    expect(plain).not.toHaveTextContent('材料を保存')
    fireEvent.click(plain)
    expect(within(plain.closest('li')!).getByRole('checkbox', { name: 'Score の発火の時点の材料を保存する' })).not.toBeChecked()
    expect(screen.queryByText(/すべて止まっています/)).not.toBeInTheDocument()
  })

  it('外すと false を送り、ほかの設定と知らないキーを残す。ほかの項目だけの変更では capture_evidence を送らない', async () => {
    const { bodies } = serve([METRIC])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    const row = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    fireEvent.change(edit.getByLabelText('CPU のしきい値'), { target: { value: '80' } })
    // 外して戻しても、変えていないのと同じ（送らない。監査の記録に触っていない変更を残さない）。
    const first = edit.getByRole('checkbox', { name: 'CPU の発火の時点の材料を保存する' })
    fireEvent.click(first)
    fireEvent.click(first)
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 80, future_key: 1 })

    // 読み直しても入ったまま（サーバーが今の値を保つ）。
    const again = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存')
    const scope = within(again.closest('li')!)
    const check = scope.getByRole('checkbox', { name: 'CPU の発火の時点の材料を保存する' })
    expect(check).toBeChecked()
    fireEvent.click(check)
    // 一度外して戻すと、変更なしに戻る。
    fireEvent.click(check)
    expect(scope.getByRole('button', { name: '保存' })).toBeDisabled()
    fireEvent.click(check)
    fireEvent.click(scope.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1]).toEqual({
      revision: '24cc5d8e-b239-4250-80fb-e6478ff2c8bc',
      config: { metric_key: 'host.cpu.usage_pct', threshold: 80, capture_evidence: false, future_key: 1 },
    })
    expect(await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効')).not.toHaveTextContent('材料を保存')
  })

  it('入っていないルールは、ほかの項目だけの変更で送らず、入れたときだけ true を送る', async () => {
    const OFF = { ...METRIC, config: { metric_key: 'host.cpu.usage_pct', threshold: 90 } }
    const { bodies } = serve([OFF])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    const row = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効')
    fireEvent.click(row)
    const edit = within(row.closest('li')!)
    fireEvent.change(edit.getByLabelText('CPU のしきい値'), { target: { value: '80' } })
    fireEvent.click(edit.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(1))
    expect(bodies('PATCH')[0].config).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 80 })

    const again = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効')
    const scope = within(again.closest('li')!)
    fireEvent.click(scope.getByRole('checkbox', { name: 'CPU の発火の時点の材料を保存する' }))
    fireEvent.click(scope.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(bodies('PATCH')).toHaveLength(2))
    expect(bodies('PATCH')[1].config).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 80, capture_evidence: true })
    expect(await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存')).toBeInTheDocument()
  })

  it('viewer にはチェックを無効にして出す', async () => {
    serve([METRIC])
    const me = { ...AUTH_DISABLED_ME, auth_enabled: true, role: 'viewer' as const }
    render(
      <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {} }}>
        <AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />
      </AuthContext.Provider>,
    )
    const row = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存')
    fireEvent.click(row)
    const check = within(row.closest('li')!).getByRole('checkbox', { name: 'CPU の発火の時点の材料を保存する' })
    expect(check).toBeChecked()
    expect(check).toBeDisabled()
  })

  it('全体が止まっている（上限 0）ときは、チェックがあっても保存しないことを一覧・印・欄で知らせる', async () => {
    serve([METRIC])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={{ ...SETTINGS, max_per_day: 0, retention_days: 0 }} />)
    const row = await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効、材料を保存（全体で停止中）')
    const notice = screen.getByText(STOPPED, { selector: '.alert-rule-evidence__stopped' })
    // 追加のフォームの一部に見えないよう、一覧の見出しの下に出す。
    expect(screen.getByRole('heading', { name: '一覧' }).compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(notice.closest('form')).toBeNull()
    fireEvent.click(row)
    const scope = within(row.closest('li')!)
    expect(scope.getByText('全体で止まっているため、今は保存しません。')).toBeInTheDocument()
    expect(scope.getByRole('checkbox', { name: 'CPU の発火の時点の材料を保存する' })).toHaveAccessibleDescription(
      new RegExp(`保存したものは、保持期間で削除しません。${PRIVACY}${STOPPED.replace(/[()（）=]/g, '.')}$`),
    )
  })

  it('止まっていても、チェックを入れたルールが無ければ一覧の上に出さない', async () => {
    serve([{ ...METRIC, config: { metric_key: 'host.cpu.usage_pct', threshold: 90 } }])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={{ ...SETTINGS, max_per_day: 0 }} />)
    await screen.findByLabelText('CPU、エラー、メトリクスしきい値、有効')
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
  })

  it.each([
    [90, 0, '保存したものは 90 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。'],
    [0, 0, '保存したものは、保持期間で削除しません。'],
    [0, 14, '保存したものの中身は 14 日で消え、保存したことと状態だけが残ります（インシデントに紐付けたものは、インシデントを消すまで中身も残ります）。'],
    [90, 14, '保存したものの中身は 14 日で消え、保存したことと状態も 90 日で消えます（インシデントに紐付けたものは、インシデントを消すまで残ります）。'],
    // 行が先に消えるときは、行の期間だけを書く。
    [30, 30, '保存したものは 30 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。'],
    [30, 60, '保存したものは 30 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。'],
  ])('残る期間は、行の保持 %i 日と中身の保持 %i 日から書く', async (rows, contents, expected) => {
    serve([])
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={{ ...SETTINGS, retention_days: rows, result_retention_days: contents }} />)
    const check = await screen.findByRole('checkbox', { name: '発火の時点の材料を保存する' })
    expect(check).toHaveAccessibleDescription(new RegExp(`件使います。${expected.replace(/[()（）]/g, '.')}保存は全体で`))
  })

  it('古いサーバー（中身の保持が無い）では、行の保持だけで書く', async () => {
    serve([])
    const old = { max_per_day: 50, max_per_key_per_day: 3, before_hours: 2, after_minutes: 30, retention_days: 90 }
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={old} />)
    expect(await screen.findByRole('checkbox', { name: '発火の時点の材料を保存する' }))
      .toHaveAccessibleDescription(/保存したものは 90 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。/)
  })

  it('設定を読めないときは、数を書かずに説明する', async () => {
    serve([])
    render(<AlertRulesPanel onError={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('タイプ'), { target: { value: 'event_pattern' } })
    expect(screen.getByRole('checkbox', { name: '発火の時点の材料を保存する' })).toHaveAccessibleDescription(
      `${EXPORT_NOTE} `
      + '発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で発火の前後のタイムラインを保存します。'
      + '保存したものは、タイムラインのスナップショットと同じ期間残り、インシデントに紐付けたものはインシデントを消すまで残ります。'
      + `保存する件数には、全体と、同じルールと対象ごとの上限があります。${PRIVACY}`,
    )
  })

  const UNDO = '戻すには、ルールの行を開いてチェックを入れ直し、保存します。'

  function ruleFile(): File {
    return new File(
      [JSON.stringify({
        format: 'vea-alert-rules', version: 1,
        rules: [{ name: 'CPU', rule_type: 'metric_threshold', is_enabled: true, alert_level: 'error', config: { metric_key: 'm', threshold: 1 } }],
      })],
      'rules.json',
      { type: 'application/json' },
    )
  }

  it.each([
    [{ rules_count: 2, capture_evidence_enabled: 2, capture_evidence_disabled: 1 },
      '読み込みで、発火の時点の材料の保存が 2 件のルールで入りました、1 件のルールで外れました（ファイルで true になっていないルールは、保存しない設定になります）。'
      + UNDO],
    [{ rules_count: 2, capture_evidence_enabled: 0, capture_evidence_disabled: 3 },
      '読み込みで、発火の時点の材料の保存が 3 件のルールで外れました（ファイルで true になっていないルールは、保存しない設定になります）。'
      + UNDO],
    [{ rules_count: 2, capture_evidence_enabled: 1, capture_evidence_disabled: 0 },
      '読み込みで、発火の時点の材料の保存が 1 件のルールで入りました。'],
    [{ rules_count: 2, capture_evidence_enabled: 0, capture_evidence_disabled: 0 }, null],
    [{ rules_count: 2 }, null],
  ])('読み込みの結果に、材料の保存が切り替わった数を出す（%j）', async (response, expected) => {
    serve([], response)
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    fireEvent.change(await screen.findByLabelText('アラートルール JSON を選択'), { target: { files: [ruleFile()] } })
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledWith('/api/alerts/rules/import', expect.any(Object)))
    if (expected === null) {
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(screen.queryByText(/材料の保存が/)).not.toBeInTheDocument()
    } else {
      expect(await screen.findByRole('status')).toHaveTextContent(expected)
    }
  })

  it('読み込みの結果に、サーバーの設定に無い通知先の名前を出す', async () => {
    serve([], { rules_count: 1, unknown_notify_targets: ['webhook:gone'] })
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    fireEvent.change(await screen.findByLabelText('アラートルール JSON を選択'), { target: { files: [ruleFile()] } })
    expect(await screen.findByRole('status')).toHaveTextContent(
      '読み込んだルールの通知先に、サーバーの設定に無い名前があります（webhook:gone）。ルールは保存しました。',
    )
  })

  it('次の読み込みを送るときに、前の結果の文を消す', async () => {
    serve([], { rules_count: 1, capture_evidence_enabled: 0, capture_evidence_disabled: 1 })
    render(<AlertRulesPanel onError={vi.fn()} evidenceSettings={SETTINGS} />)
    const input = await screen.findByLabelText('アラートルール JSON を選択')
    fireEvent.change(input, { target: { files: [ruleFile()] } })
    expect(await screen.findByText(/1 件のルールで外れました/)).toBeInTheDocument()
    const realFetch = globalThis.fetch as ReturnType<typeof vi.fn>
    realFetch.mockImplementationOnce(async () => jsonResponse({ detail: 'bad' }, 422))
    fireEvent.change(input, { target: { files: [ruleFile()] } })
    await waitFor(() => expect(screen.queryByText(/1 件のルールで外れました/)).not.toBeInTheDocument())
  })

  it('ファイルを選んだ時点で、前の結果の文を消す（読めないファイルで送らないときも）', async () => {
    serve([], { rules_count: 1, capture_evidence_enabled: 0, capture_evidence_disabled: 1 })
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} evidenceSettings={SETTINGS} />)
    const input = await screen.findByLabelText('アラートルール JSON を選択')
    fireEvent.change(input, { target: { files: [ruleFile()] } })
    expect(await screen.findByText(/1 件のルールで外れました/)).toBeInTheDocument()
    fireEvent.change(input, { target: { files: [new File(['{'], 'broken.json', { type: 'application/json' })] } })
    expect(screen.queryByText(/1 件のルールで外れました/)).not.toBeInTheDocument()
    await waitFor(() => expect(onError).toHaveBeenLastCalledWith(expect.stringMatching(/./)))
  })
})
