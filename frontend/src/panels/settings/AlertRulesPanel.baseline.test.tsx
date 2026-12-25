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

const TYPES_URL = '/api/events/event-types?limit=500'

/** ルールの API の代わり。`reject` を入れると、保存と追加を 422 にする。`rules()` は今の一覧を差し替える。 */
function serve(initial: Record<string, unknown>[], { types = ['vim.event.A', 'vim.event.New'] }: { types?: unknown } = {}) {
  let rules = initial
  const server = { reject: null as string | null, stale: false, types, wait: null as Promise<void> | null }
  const json = (data: unknown, status = 200, headers = {}) => new Response(
    JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json', ...headers } },
  )
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/metrics/catalog') return json({ metrics: [] })
    if (url === '/api/event-patterns') return json([])
    if (url === TYPES_URL) return server.types === null ? json({ detail: 'offline' }, 500) : json({ event_types: server.types })
    if (init?.method !== 'PATCH' && init?.method !== 'POST') return json(rules)
    if (server.wait) await server.wait
    if (server.reject) return json({ detail: server.reject }, 422)
    if (server.stale) return json({ detail: 'changed' }, 409, { 'X-VEA-Error-Code': 'alert_rule_stale' })
    const { revision: sent, ...body } = JSON.parse(String(init.body))
    if (init.method === 'POST') {
      rules = [...rules, { ...BASELINE, ...body, is_enabled: true, id: 100 + rules.length }]
      return json(rules[rules.length - 1], 201)
    }
    expect(sent).toBe(revision)
    rules = rules.map((r) => (url.endsWith(`/${r.id}`) ? { ...r, ...body, revision: nextRevision } : r))
    return json(rules.find((r) => url.endsWith(`/${r.id}`)))
  })
  vi.stubGlobal('fetch', fetchMock)
  const bodies = (method: string) => fetchMock.mock.calls
    .filter((call) => call[1]?.method === method)
    .map((call) => JSON.parse(String(call[1]!.body)))
  return Object.assign(() => bodies('PATCH'), {
    server,
    posts: () => bodies('POST'),
    typeRequests: () => fetchMock.mock.calls.filter((call) => call[0] === TYPES_URL).length,
    asked: (url: string) => fetchMock.mock.calls.some((call) => call[0] === url),
    setRules: (next: Record<string, unknown>[]) => { rules = next },
  })
}

async function openRow(name: string) {
  const summary = await screen.findByLabelText(new RegExp(`^${name}、`))
  fireEvent.click(summary)
  return { summary, edit: within(summary.closest('li')!) }
}

const EXCLUDED = '除く種別（1 行に 1 つ）'
const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } })
const lines = (count: number) => Array.from({ length: count }, (_, i) => `t${i}`)

type Edit = ReturnType<typeof within>
const excludedOf = (edit: Edit) => edit.getByLabelText(`Usual の${EXCLUDED}`)
const evidenceOf = (edit: Edit) => edit.getByLabelText('Usual の発火の時点の材料を保存する')
const candidateOf = (edit: Edit) => edit.getByLabelText('Usual の除く種別を、記録のある種別から探す')
const addTypeOf = (edit: Edit) => edit.getByRole('button', { name: 'Usual の除く種別に加える' })
const LEFT = /^まだ加えていない種別があります。「加える」を押すか、欄を空にしてください。/
const saveOf = (edit: Edit) => edit.getByRole('button', { name: '保存' })

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('平常との比較のルールの一覧と行（Issue #576 の PR D1・D2）', () => {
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

  it('名前・レベル・有効だけを変えたときは、設定を送らない', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(edit.queryByLabelText(/しきい値|再通知間隔|メトリクスキー|アラートの分け方|まとめ方/)).toBeNull()
    expect(saveOf(edit)).toBeDisabled()
    change(edit.getByLabelText('Usual のルール名'), 'Usual 2')
    change(edit.getByLabelText('Usual のアラートレベル'), 'critical')
    fireEvent.click(edit.getByLabelText('Usual を有効にする'))
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, name: 'Usual 2', alert_level: 'critical', is_enabled: false },
    ]))
    expect(await screen.findByLabelText('Usual 2、クリティカル、平常との比較、無効、材料を保存')).toHaveTextContent('除く種別 2 件')
  })

  it('除く種別だけを変えると、材料の設定は送らず、空白・空の行・重複を除いて送る', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B')
    change(excludedOf(edit), ' vim.event.B \n\nvim.event.C\nvim.event.B\n')
    // 打っている間は、書いたとおりに残す。
    expect(excludedOf(edit)).toHaveValue(' vim.event.B \n\nvim.event.C\nvim.event.B\n')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, config: { exclude_event_types: ['vim.event.B', 'vim.event.C'] } },
    ]))
    await waitFor(() => expect(excludedOf(edit)).toHaveValue('vim.event.B\nvim.event.C'))
  })

  it('材料だけを変えると、除く種別はそのまま送る', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(evidenceOf(edit)).toBeChecked()
    fireEvent.click(evidenceOf(edit))
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, config: { exclude_event_types: ['vim.event.A', 'vim.event.B'], capture_evidence: false } },
    ]))
  })

  it('材料の説明は、vCenter に絞ることと、保存しないものを書く', async () => {
    serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(evidenceOf(edit)).toHaveAccessibleDescription(/その vCenter に絞って保存します.*対象の状態と影響範囲は保存しません。/)
  })

  it('空にすると、キーを消す', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow('Usual')
    change(excludedOf(edit), '\n')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([{ revision, config: {} }]))
    await waitFor(() => expect(summary).not.toHaveTextContent('除く種別'))
  })

  it('空白・空の行・順序だけの違いでは、保存できない（名前と一緒でも設定を送らない）', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(excludedOf(edit), 'vim.event.B\n\n vim.event.A\n')
    expect(saveOf(edit)).toBeDisabled()
    change(edit.getByLabelText('Usual のルール名'), 'Usual 2')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([{ revision, name: 'Usual 2' }]))
  })

  it('保存されている使えない値は、ほかの設定を変えたときに外す', async () => {
    const patches = serve([{ ...BASELINE, config: { exclude_event_types: ['a', 1] } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    fireEvent.click(evidenceOf(edit))
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, config: { exclude_event_types: ['a'], capture_evidence: true } },
    ]))
  })

  it('画面の知らない設定が原因の 422 は、除く種別の欄に付けず、上の帯で日本語で知らせる', async () => {
    const patches = serve([{ ...BASELINE, config: { exclude_event_types: ['a'], weeks: 3 } }])
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow('Usual')
    patches.server.reject = 'baseline_unusual config does not accept: weeks'
    fireEvent.click(evidenceOf(edit))
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(onError).toHaveBeenCalledWith(
      'Usual: サーバーが受け付けない設定（weeks）が残っているため、保存できません。ルールを作り直してください。',
    ))
    // 消えたのではなく、送っている（黙って消さない）。
    expect(patches()[0].config).toEqual({ exclude_event_types: ['a'], weeks: 3, capture_evidence: true })
    expect(excludedOf(edit)).not.toHaveAttribute('aria-invalid')
    expect(excludedOf(edit)).not.toHaveFocus()
    expect(edit.queryByText(/サーバーが受け付けない設定/)).toBeNull()
  })

  it('改行を含む種別は、除く種別を変えなければ、数え方も中身もそのままにする', async () => {
    const types = lines(150).map((type) => `${type}\n${type}b`)
    const patches = serve([{ ...BASELINE, config: { exclude_event_types: types } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow('Usual')
    expect(summary).toHaveTextContent('除く種別 150 件')
    expect(edit.getByText(/今は 150 件です。/)).toBeInTheDocument()
    expect(excludedOf(edit)).not.toHaveAttribute('aria-invalid')
    fireEvent.click(evidenceOf(edit))
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, config: { exclude_event_types: types, capture_evidence: true } },
    ]))
    // 変えると、1 行ずつの種別になる。
    change(excludedOf(edit), 'a\nb\nc')
    expect(edit.getByText(/今は 3 件です。/)).toBeInTheDocument()
  })

  it('保存の間は、除く種別も候補の欄も変えられない', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    let respond = () => {}
    patches.server.wait = new Promise((resolve) => { respond = resolve })
    change(excludedOf(edit), 'x')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(excludedOf(edit)).toHaveAttribute('readonly'))
    expect(candidateOf(edit)).toHaveAttribute('readonly')
    expect(addTypeOf(edit)).toBeDisabled()
    respond()
    await waitFor(() => expect(excludedOf(edit)).not.toHaveAttribute('readonly'))
  })

  it('多すぎる種別は、理由を欄に付け、保存で欄へ移って送らない', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(excludedOf(edit), lines(201).join('\n'))
    expect(excludedOf(edit)).toHaveAttribute('aria-invalid', 'true')
    expect(excludedOf(edit)).toHaveAccessibleDescription(/^除く種別は 200 件までです（今は 201 件）。/)
    expect(edit.getByLabelText('Usual のルール名')).not.toHaveAttribute('aria-invalid')
    fireEvent.click(saveOf(edit))
    expect(excludedOf(edit)).toHaveFocus()
    expect(patches()).toEqual([])
    change(excludedOf(edit), lines(200).join('\n'))
    expect(excludedOf(edit)).not.toHaveAttribute('aria-invalid')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toHaveLength(1))
  })

  it('サーバーの 422 は、日本語で欄に付けて移り、直すと消える', async () => {
    const patches = serve([BASELINE])
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow('Usual')
    patches.server.reject = 'baseline_unusual config.exclude_event_types must have at most 200 items of at most 512 characters'
    change(excludedOf(edit), 'x')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(excludedOf(edit)).toHaveFocus())
    expect(excludedOf(edit)).toHaveAttribute('aria-invalid', 'true')
    expect(excludedOf(edit)).toHaveAccessibleDescription(/^除く種別は 200 件まで、1 件 512 文字までで入力してください。/)
    expect(excludedOf(edit)).toHaveValue('x')
    expect(onError.mock.calls.flat().filter(Boolean)).toEqual([])
    change(excludedOf(edit), 'y')
    expect(excludedOf(edit)).not.toHaveAttribute('aria-invalid')
  })

  it('409 では下書きを残して知らせ、破棄すると今の値に戻す', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(excludedOf(edit), 'mine')
    patches.server.stale = true
    fireEvent.click(saveOf(edit))
    expect(await edit.findByRole('alert')).toHaveTextContent(/上書きを防ぐため保存できません/)
    expect(excludedOf(edit)).toHaveValue('mine')
    expect(saveOf(edit)).toBeDisabled()
    patches.setRules([{ ...BASELINE, config: { exclude_event_types: ['theirs'] }, revision: nextRevision }])
    fireEvent.click(edit.getByRole('button', { name: '編集を破棄して読み直す' }))
    await waitFor(() => expect(excludedOf(edit)).toHaveValue('theirs'))
  })

  it('種別を加えている間だけ、保存すると解消することを読み上げの領域に出す', async () => {
    serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    const notice = /^保存すると、加えた種別で発火中のアラートを、/
    expect(edit.queryByText(notice)).toBeNull()
    change(excludedOf(edit), 'vim.event.A')
    expect(edit.queryByText(notice)).toBeNull()
    change(excludedOf(edit), 'vim.event.A\nvim.event.C')
    expect(edit.getByText(notice)).toHaveTextContent('次の評価で通知を出さずに解消します。')
    expect(edit.getByText(notice).closest('[aria-live="polite"]')).not.toBeNull()
    expect(excludedOf(edit)).toHaveAccessibleDescription(/保存すると、加えた種別で/)
    fireEvent.click(edit.getByLabelText('Usual を有効にする'))
    expect(edit.getByText(notice)).toHaveTextContent('ルールを有効に戻した後の評価で')
  })

  it('viewer には変更できない形で出す', async () => {
    const api = serve([BASELINE])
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
    expect(excludedOf(edit)).toHaveAttribute('readonly')
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B')
    expect(evidenceOf(edit)).toBeDisabled()
    expect(edit.queryByRole('button', { name: /加える/ })).toBeNull()
    expect(edit.queryByRole('combobox', { name: /探す/ })).toBeNull()
    expect(api.asked(TYPES_URL)).toBe(false)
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

  it('除く種別が上限（200 件・512 文字）でも、書き出して読み込める', () => {
    const config = { exclude_event_types: [...lines(199), '😀'.repeat(512)] }
    const file = buildAlertRulesExportPayload([alertRuleRowSchema.parse({ ...BASELINE, config })])
    expect(alertRulesFileSchema.parse(JSON.parse(JSON.stringify(file))).rules[0].config).toEqual(config)
  })
})

describe('除く種別を、記録のある種別から加える', () => {
  const candidate = candidateOf
  const addButton = addTypeOf

  it('候補を出し、Enter とボタンで末尾に加え、結果を読み上げる', async () => {
    serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    const listId = candidate(edit).getAttribute('list')!
    await waitFor(() => expect([...document.getElementById(listId)!.querySelectorAll('option')].map((o) => o.value))
      .toEqual(['vim.event.A', 'vim.event.New']))
    change(candidate(edit), ' vim.event.New ')
    expect(edit.getByRole('status')).toHaveTextContent('「加える」を押すまで、除く種別には入りません。')
    fireEvent.keyDown(candidate(edit), { key: 'Enter' })
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B\nvim.event.New')
    expect(candidate(edit)).toHaveValue('')
    expect(edit.getByRole('status')).toHaveTextContent('「vim.event.New」を加えました。')
    change(candidate(edit), 'vim.event.A')
    fireEvent.click(addButton(edit))
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B\nvim.event.New')
    expect(edit.getByRole('status')).toHaveTextContent('「vim.event.A」は、もう入っています。')
    // 空のまま押しても、空の行を足さない。
    fireEvent.click(addButton(edit))
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B\nvim.event.New')
    // 欄から消えたら、加えたという文も消す。
    change(excludedOf(edit), '')
    expect(edit.getByRole('status')).toBeEmptyDOMElement()
  })

  it('加えていない文字が残っていたら、保存を止めて候補の欄に理由を出し、加えると保存できる', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(candidate(edit), 'left')
    // ほかに変更が無ければ、今までどおり保存は押せない。
    expect(saveOf(edit)).toBeDisabled()
    expect(candidate(edit)).not.toHaveAttribute('aria-invalid')
    fireEvent.click(evidenceOf(edit))
    fireEvent.click(saveOf(edit))
    expect(candidate(edit)).toHaveFocus()
    expect(candidate(edit)).toHaveAttribute('aria-invalid', 'true')
    expect(candidate(edit)).toHaveAccessibleDescription(LEFT)
    expect(edit.getByText(LEFT)).toHaveClass('field-error')
    // 同じことを言う案内は重ねない。
    expect(edit.getByRole('status')).toBeEmptyDOMElement()
    expect(excludedOf(edit)).not.toHaveAttribute('aria-invalid')
    expect(patches()).toEqual([])
    fireEvent.click(addButton(edit))
    expect(candidate(edit)).not.toHaveAttribute('aria-invalid')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([
      { revision, config: { exclude_event_types: ['vim.event.A', 'vim.event.B', 'left'], capture_evidence: false } },
    ]))
  })

  it('候補の欄を空にしても、理由が消えて保存できる', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(edit.getByLabelText('Usual のルール名'), 'Usual 2')
    change(candidate(edit), 'left')
    fireEvent.click(saveOf(edit))
    expect(edit.getByText(LEFT)).toBeInTheDocument()
    change(candidate(edit), ' ')
    expect(edit.queryByText(LEFT)).toBeNull()
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(patches()).toEqual([{ revision, name: 'Usual 2' }]))
  })

  it('競合の下書きを破棄すると、候補の欄も空に戻す', async () => {
    const patches = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(excludedOf(edit), 'mine')
    patches.server.stale = true
    fireEvent.click(saveOf(edit))
    const discard = await edit.findByRole('button', { name: '編集を破棄して読み直す' })
    change(candidate(edit), 'left')
    fireEvent.click(discard)
    await waitFor(() => expect(candidate(edit)).toHaveValue(''))
  })

  it('読み直しで種類が変わったルールに、候補の欄の文字を残さない', async () => {
    const api = serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(candidate(edit), 'left')
    const reload = async (rule: Record<string, unknown>) => {
      api.setRules([rule])
      const form = within(document.querySelector<HTMLElement>('form.alert-rules-add-form')!)
      change(form.getByLabelText('ルール名'), 'New')
      await waitFor(() => expect(form.getByRole('button', { name: '追加' })).toBeEnabled())
      fireEvent.click(form.getByRole('button', { name: '追加' }))
    }
    await reload({ ...BASELINE, rule_type: 'event_score', config: { threshold: 60 } })
    const threshold = await edit.findByLabelText('Usual のしきい値')
    change(threshold, '70')
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(api()).toHaveLength(1))
    await reload(BASELINE)
    await waitFor(() => expect(candidate(edit)).toHaveValue(''))
  })

  it('加えて上限を超えたら、理由をその場で知らせる（サーバーの理由は、欄へ移って読むので重ねない）', async () => {
    const patches = serve([{ ...BASELINE, config: { exclude_event_types: lines(200) } }])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    expect(edit.queryByRole('alert')).toBeNull()
    change(candidate(edit), 'one.more')
    fireEvent.click(addButton(edit))
    expect(edit.getByRole('alert')).toHaveTextContent(/^除く種別は 200 件までです（今は 201 件）。/)
    expect(edit.getByRole('status')).toHaveTextContent(/^「one.more」を加えました。$/)
    change(excludedOf(edit), 'x')
    expect(edit.queryByRole('alert')).toBeNull()
    patches.server.reject = 'baseline_unusual config.exclude_event_types must be an array of non-empty strings'
    fireEvent.click(saveOf(edit))
    await waitFor(() => expect(excludedOf(edit)).toHaveFocus())
    expect(edit.queryByRole('alert')).toBeNull()
  })

  it('候補は文字列だけを出す', async () => {
    serve([BASELINE], { types: [1, null, 'ok', { a: 1 }] })
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    const list = document.getElementById(candidate(edit).getAttribute('list')!)!
    await waitFor(() => expect([...list.querySelectorAll('option')].map((o) => o.value)).toEqual(['ok']))
  })

  it('候補を読めなかったら、行を開き直したときと、タイプを選んだときに 1 回ずつ読み直し、読めたら読まない', async () => {
    const api = serve([BASELINE], { types: null })
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { summary, edit } = await openRow('Usual')
    const list = document.getElementById(candidate(edit).getAttribute('list')!)!
    const settled = () => new Promise((resolve) => setTimeout(resolve, 20))
    await waitFor(() => expect(api.typeRequests()).toBe(1))
    await settled()
    expect(api.typeRequests()).toBe(1)
    fireEvent.click(summary)
    await settled()
    expect(api.typeRequests()).toBe(1)
    fireEvent.click(summary)
    await waitFor(() => expect(api.typeRequests()).toBe(2))
    await settled()
    api.server.types = ['late']
    const type = screen.getByRole('combobox', { name: 'タイプ' })
    change(type, 'baseline_unusual')
    await waitFor(() => expect(list.querySelectorAll('option')).toHaveLength(1))
    expect(api.typeRequests()).toBe(3)
    change(type, 'event_score')
    change(type, 'baseline_unusual')
    await settled()
    expect(api.typeRequests()).toBe(3)
  })

  it('変換の確定の Enter では加えない', async () => {
    serve([BASELINE])
    render(<AlertRulesPanel onError={vi.fn()} />)
    const { edit } = await openRow('Usual')
    change(candidate(edit), 'x')
    fireEvent.keyDown(candidate(edit), { key: 'Enter', isComposing: true })
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B')
  })

  it.each([['読めない', null], ['想定外の形', 'x']])('候補が%sときも、手で加えられ、誤りは出さない', async (_, types) => {
    const api = serve([BASELINE], { types })
    const onError = vi.fn()
    render(<AlertRulesPanel onError={onError} />)
    const { edit } = await openRow('Usual')
    await waitFor(() => expect(api.asked(TYPES_URL)).toBe(true))
    change(candidate(edit), 'plugin.x')
    fireEvent.click(addButton(edit))
    expect(excludedOf(edit)).toHaveValue('vim.event.A\nvim.event.B\nplugin.x')
    expect(onError.mock.calls.flat().filter(Boolean)).toEqual([])
  })
})

describe('平常との比較のルールの追加（Issue #576 の PR D2）', () => {
  const form = () => within(document.querySelector<HTMLElement>('form.alert-rules-add-form')!)
  const type = () => form().getByRole('combobox', { name: 'タイプ' })
  const add = () => fireEvent.click(form().getByRole('button', { name: '追加' }))

  async function openForm(...args: Parameters<typeof serve>) {
    const api = serve(...args)
    render(<AlertRulesPanel onError={vi.fn()} />)
    await screen.findByRole('combobox', { name: 'タイプ' })
    return api
  }

  it('タイプの最後に出し、選ぶまで種別の候補は読まない', async () => {
    const api = await openForm([])
    expect(within(type()).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'イベントスコア', 'メトリクスしきい値', '障害パターン', '状態と期限', '平常との比較',
    ])
    expect(api.asked(TYPES_URL)).toBe(false)
    change(type(), 'baseline_unusual')
    await waitFor(() => expect(api.asked(TYPES_URL)).toBe(true))
    expect(form().queryByLabelText(/しきい値|再通知間隔|メトリクスキー|アラートの分け方|まとめ方/)).toBeNull()
  })

  it('知らせ方を、常に見える文と、欄に結び付けた説明で書く', async () => {
    await openForm([])
    change(type(), 'baseline_unusual')
    expect(form().getByText(/使い始めの約 2 週間は、比べる過去が足りないため発火しません。/).closest('details')).toBeNull()
    const field = form().getByLabelText(EXCLUDED)
    for (const text of [
      /発火したときに 1 回だけ知らせます/, /回復は知らせません。手では解消できません。/, /通知履歴・概要・タイムラインに出ます/, /200 件まで、1 件 512 文字まで/,
    ]) expect(field).toHaveAccessibleDescription(text)
  })

  it('除く種別と材料を付けて追加し、欄を空に戻す', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    change(form().getByLabelText(EXCLUDED), 'b\n a \nb\n')
    fireEvent.click(form().getByLabelText('発火の時点の材料を保存する'))
    add()
    await waitFor(() => expect(api.posts()).toEqual([{
      name: 'New', rule_type: 'baseline_unusual', alert_level: 'warning',
      config: { exclude_event_types: ['b', 'a'], capture_evidence: true },
    }]))
    await waitFor(() => expect(form().getByLabelText(EXCLUDED)).toHaveValue(''))
    expect(await screen.findByLabelText(/^New、/)).toHaveTextContent('除く種別 2 件')
  })

  it('除く種別が空なら、キーを送らない。前の種類の使えない値は、確かめも送りもしない', async () => {
    const api = await openForm([])
    change(form().getByLabelText('しきい値'), '101')
    change(type(), 'entity_state')
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    add()
    await waitFor(() => expect(api.posts().map((body) => body.config)).toEqual([{}]))
  })

  it('種類を替えると除く種別を送らず、戻すと下書きが残っている', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText(EXCLUDED), lines(201).join('\n'))
    change(form().getByLabelText('ルール名'), 'New')
    add()
    expect(form().getByLabelText(EXCLUDED)).toHaveFocus()
    expect(form().getByLabelText(EXCLUDED)).toHaveAttribute('aria-invalid', 'true')
    expect(form().getByLabelText('ルール名')).not.toHaveAttribute('aria-invalid')
    expect(api.posts()).toEqual([])
    change(type(), 'entity_state')
    change(type(), 'baseline_unusual')
    expect(form().getByLabelText(EXCLUDED)).toHaveValue(lines(201).join('\n'))
    expect(form().getByLabelText(EXCLUDED)).not.toHaveAttribute('aria-invalid')
    change(type(), 'event_score')
    add()
    await waitFor(() => expect(api.posts().map((body) => body.config)).toEqual([{ threshold: 60, cooldown_minutes: 10 }]))
  })

  it('加えていない文字が残っていたら、追加を止めて候補の欄に理由を出し、加えると追加できる', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    const candidate = form().getByLabelText('記録のある種別から探す')
    change(candidate, 'left')
    add()
    expect(candidate).toHaveFocus()
    expect(candidate).toHaveAttribute('aria-invalid', 'true')
    expect(candidate).toHaveAccessibleDescription(LEFT)
    expect(api.posts()).toEqual([])
    fireEvent.keyDown(candidate, { key: 'Enter' })
    expect(form().queryByText(LEFT)).toBeNull()
    add()
    await waitFor(() => expect(api.posts().map((body) => body.config)).toEqual([{ exclude_event_types: ['left'] }]))
    await waitFor(() => expect(form().getByLabelText(EXCLUDED)).toHaveValue(''))
    expect(candidate).toHaveValue('')
  })

  it('種類を替えると候補の欄を空にし、ほかの種類の追加を止めない', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    change(form().getByLabelText('記録のある種別から探す'), 'left')
    change(type(), 'event_score')
    change(type(), 'baseline_unusual')
    expect(form().getByLabelText('記録のある種別から探す')).toHaveValue('')
    change(form().getByLabelText('記録のある種別から探す'), 'left')
    change(type(), 'event_score')
    add()
    await waitFor(() => expect(api.posts()).toHaveLength(1))
  })

  it('追加の応答を待つ間に打った除く種別は消さない', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    change(form().getByLabelText(EXCLUDED), 'a')
    let respond = () => {}
    api.server.wait = new Promise((resolve) => { respond = resolve })
    add()
    await waitFor(() => expect(api.posts()).toHaveLength(1))
    change(form().getByLabelText(EXCLUDED), 'next')
    respond()
    await waitFor(() => expect(form().getByLabelText('ルール名')).toHaveValue(''))
    expect(form().getByLabelText(EXCLUDED)).toHaveValue('next')
  })

  it('追加の欄を直すと、理由が消える', async () => {
    await openForm([])
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    change(form().getByLabelText(EXCLUDED), lines(201).join('\n'))
    add()
    expect(form().getByLabelText(EXCLUDED)).toHaveAttribute('aria-invalid', 'true')
    change(form().getByLabelText(EXCLUDED), 'a')
    expect(form().getByLabelText(EXCLUDED)).not.toHaveAttribute('aria-invalid')
    expect(form().queryByText(/^除く種別は 200 件までです/)).toBeNull()
  })

  it('サーバーの 422 は、日本語で欄に付けて移る', async () => {
    const api = await openForm([])
    api.server.reject = 'baseline_unusual config.exclude_event_types must be an array of non-empty strings'
    change(type(), 'baseline_unusual')
    change(form().getByLabelText('ルール名'), 'New')
    change(form().getByLabelText(EXCLUDED), 'x')
    add()
    await waitFor(() => expect(form().getByLabelText(EXCLUDED)).toHaveFocus())
    expect(form().getByLabelText(EXCLUDED)).toHaveAccessibleDescription(/^サーバーが受け付けない種別があります。/)
    expect(form().getByLabelText(EXCLUDED)).toHaveValue('x')
  })

  it('候補の欄の Enter では、フォームを送らない', async () => {
    const api = await openForm([])
    change(type(), 'baseline_unusual')
    const candidate = form().getByLabelText('記録のある種別から探す')
    for (const value of ['', 'vim.event.New']) {
      change(candidate, value)
      // 既定の動き（フォームの送信）を止めたら false が返る。
      expect(fireEvent.keyDown(candidate, { key: 'Enter' })).toBe(false)
    }
    expect(form().getByLabelText(EXCLUDED)).toHaveValue('vim.event.New')
    expect(api.posts()).toEqual([])
  })
})
