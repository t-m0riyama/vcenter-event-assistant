/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createRef, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Role } from '../../api/schemas'
import type { IncidentDetail } from '../../api/schemas/incidents'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { answerConfirm } from '../../test/confirmDialog'
import { INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LOG_LINKS } from '../../test/incidentFixtures'
import { GENERATED } from '../../test/incidentLlmFixtures'
import { IncidentDetails, type IncidentDraftHandle } from './IncidentDetails'
import { IncidentsPanel } from './IncidentsPanel'
import { incidentRowId, revealIncidentRow } from './revealIncidentRow'

const json = (data: unknown, status = 200) =>
  new Response(status === 204 ? null : JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
const AT = INCIDENT_DETAIL.events[0].occurred_at
const RUN: IncidentDetail['diagnostic_runs'][number] = {
  id: 4, incident_id: INCIDENT_ID, command_kind: 'builtin', command_ref: 'esxi.nic-stats', command_title: 'NIC の統計',
  command_line: 'x', executed: true, params: {}, target_id: INCIDENT_ID, product: 'esxi', host_name: 'esx', ssh_host: 'h',
  ssh_port: 22, ssh_username: 'u', status: 'succeeded', exit_status: 0, error_code: null, stdout_truncated: false,
  stderr_truncated: false, elapsed_ms: 1, started_at: AT, finished_at: AT, run_by: 'op',
}
const DETAIL: IncidentDetail = { ...INCIDENT_DETAIL, logs: INCIDENT_LOG_LINKS, diagnostic_runs: [RUN] }
const summary = (id: number) => ({
  id, incident_id: INCIDENT_ID, kind: 'investigation_summary', target_scope: 'all', period_from: GENERATED.period_from,
  period_to: GENERATED.period_to, generated_by: `作成者${id}`, generated_at: GENERATED.generated_at, input_sha256: 'a'.repeat(64),
})
const evidence = (id: string, kind: string, ref: unknown, at: string | null = AT) =>
  ({ id, ref: { kind, id: ref }, label: `根拠${id}`, occurred_at_utc: at })
const text = (id: number, items: ReturnType<typeof evidence>[] = GENERATED.evidence as never) => json({
  ...GENERATED, ...summary(id), dropped_sentences: undefined, evidence: items,
  body: { period_summary: [{ text: '接続が切れました。', refs: items.map((item) => item.id) }], suspects: [], next_checks: [] },
})

/** `hang` は、要求が止められるまで応答しない（止められた理由で失敗する）。 */
type Reply = Response | Promise<Response> | Error | 'hang'
let lists: Reply[]
let texts: Reply[]
let deletes: Reply[]
let posts: Reply[]
let patches: Reply[]
let detail: Reply | null
/** 詳細の応答（出した順に使う）。無くなったら `detail`、それも無ければ DETAIL。 */
let details: Reply[]
let calls: { url: string; method: string; body?: unknown }[]
const LIST = `/api/incidents/${INCIDENT_ID}/llm-texts`
const callsTo = (url: string, method = 'GET') => calls.filter((call) => call.url === url && call.method === method)
const onMissing = vi.fn()
const draftHandle = createRef<IncidentDraftHandle>()
const onRefresh = vi.fn(() => Promise.resolve(true))

function deferred() {
  let resolve!: (r: Response) => void
  const promise = new Promise<Response>((r) => { resolve = r })
  return { promise, resolve: (r: Response) => act(async () => { resolve(r); await promise }) }
}

function Tree({ role = 'viewer', active = true, initial = DETAIL }: { role?: Role; active?: boolean; initial?: IncidentDetail }) {
  const [incident, setIncident] = useState(initial)
  const roles: Role[] = ['viewer', 'operator', 'admin']
  return (
    <AuthContext.Provider value={{
      me: { ...AUTH_DISABLED_ME, role }, hasRole: (minimum) => roles.indexOf(role) >= roles.indexOf(minimum), logout: vi.fn(), refresh: vi.fn(),
    }}>
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <IncidentDetails ref={draftHandle} incident={incident} active={active} canRunDiagnostics={false} onDiagnosticDialog={vi.fn()}
          onChange={setIncident} onRefresh={onRefresh} onDeleted={vi.fn()} onMissing={onMissing} onOpenSnapshot={vi.fn()} />
      </TimeZoneContext.Provider>
    </AuthContext.Provider>
  )
}

const section = () => screen.queryByRole('region', { name: '保存した要約' })
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const openFirst = async () => fireEvent.click((await screen.findAllByRole('button', { name: /^文を開く: 調査の要約・生成 / }))[0])

beforeEach(() => {
  lists = []
  texts = []
  deletes = []
  posts = []
  patches = []
  detail = null
  details = []
  calls = []
  onMissing.mockClear()
  onRefresh.mockClear()
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const reply = method === 'DELETE' ? deletes.shift() : method === 'POST' ? posts.shift() : method === 'PATCH' ? patches.shift() : url === LIST ? lists.shift() : url.startsWith(LIST) ? texts.shift()
      : url === `/api/incidents/${INCIDENT_ID}` ? details.shift() ?? detail ?? json(DETAIL) : json([])
    if (reply instanceof Error) return Promise.reject(reply)
    if (reply === 'hang') {
      return new Promise((_, reject) => { init?.signal?.addEventListener('abort', () => reject(init.signal!.reason as Error)) })
    }
    return Promise.resolve(reply ?? json({ detail: 'モックの応答が無い' }, 500))
  }))
})
afterEach(() => vi.unstubAllGlobals())

describe('インシデントの詳細の「保存した要約」（Issue #555 の PR F2a）', () => {
  it('viewer にも種類・生成の時刻と人・期間を出し、開くと文を読める。削除は出さない', async () => {
    lists = [json({ items: [summary(2), summary(1)] })]
    texts = [text(2)]
    render(<Tree />)
    const items = within(await screen.findByRole('list', { name: '保存した要約' })).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent(/調査の要約.*生成: .+（作成者2）.*期間: .+ ～ .+/)
    expect(within(section()!).queryByRole('button', { name: /^削除/ })).not.toBeInTheDocument()
    await openFirst()
    expect(await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })).toHaveTextContent('接続が切れました。')
    expect(callsTo(`${LIST}/2`)).toHaveLength(1)
  })

  it('応答まで・0 件・経路の無い古いサーバーでは区画ごと出さず、失敗なら再試行を出す', async () => {
    const wait = deferred()
    lists = [wait.promise]
    const first = render(<Tree />)
    expect(section()).toBeNull()
    await wait.resolve(json({ items: [] }))
    expect(section()).toBeNull()
    first.unmount()
    lists = [json({ detail: 'Not Found' }, 404)]
    const second = render(<Tree />)
    await settle()
    expect(section()).toBeNull()
    expect(onMissing).not.toHaveBeenCalled()
    second.unmount()
    lists = [json({ detail: '落ちた' }, 500), json({ items: [] })]
    render(<Tree />)
    fireEvent.click(await screen.findByRole('button', { name: '保存した要約を再試行' }))
    expect(await screen.findByText('保存した要約はありません。')).toBeInTheDocument()
  })

  it('インシデントが消えていたら、一覧へ戻すよう知らせる', async () => {
    lists = [json({ detail: 'Incident not found' }, 404)]
    render(<Tree />)
    await waitFor(() => expect(onMissing).toHaveBeenCalled())
  })

  it('タブに戻ると読み直し、「一覧を読み直す」は詳細も読み直す。開いた文は残る', async () => {
    lists = [json({ items: [summary(1)] }), json({ items: [summary(2), summary(1)] }), json({ items: [summary(1)] })]
    texts = [text(1)]
    const { rerender } = render(<Tree />)
    await openFirst()
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    rerender(<Tree active={false} />)
    rerender(<Tree />)
    await waitFor(() => expect(screen.getAllByRole('button', { name: /^文を(開く|閉じる)/ })).toHaveLength(2))
    fireEvent.click(button('一覧を読み直す'))
    expect(await screen.findByText('一覧を読み直しました（1 件）。')).toBeInTheDocument()
    expect(onRefresh).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
    expect(callsTo(`${LIST}/1`)).toHaveLength(1)
  })
})

describe('根拠から写しの行へ移る（計画書 5.3）', () => {
  const show = async (items: ReturnType<typeof evidence>[]) => {
    lists = [json({ items: [summary(1)] })]
    texts = [text(1, items)]
    render(<Tree />)
    await openFirst()
    return screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
  }

  it.each([
    ['incident_event', 1, AT, 'event'],
    ['incident_alert', 1, AT, 'alert'],
    ['incident_log', 5, '2026-03-22T00:05:00+00:00', 'log'],
    ['incident_log', 6, '2026-03-22T00:06:00+00:00', 'log'],
    ['incident_snapshot', 1, '2026-03-22T00:59:00+00:00', 'snapshot'],
    ['incident_diagnostic_run', 4, AT, 'diagnostic'],
  ])('%s %s の根拠を押すと、その行へフォーカスを移し、離れるまで強調する', async (kind, id, at, row) => {
    const result = await show([evidence('X1', kind, id, at)])
    fireEvent.click(within(result).getByRole('button', { name: '根拠 根拠X1 の行へ移る' }))
    const target = document.getElementById(`incident-${INCIDENT_ID}-${row}-${id}`)!
    expect(target).toHaveFocus()
    expect(target).toHaveAttribute('data-revealed')
    expect(target.scrollIntoView).toHaveBeenCalled()
    target.blur()
    expect(target).not.toHaveAttribute('data-revealed')
  })

  it('紐付けを外した行は、リンクにせずそう書く', async () => {
    const result = await show([
      evidence('E9', 'incident_event', 99), evidence('S9', 'incident_snapshot', 9, null),
    ])
    for (const id of ['E9', 'S9']) expect(result).toHaveTextContent(`根拠${id}（紐付けを外した行）`)
    expect(within(result).queryByRole('button')).not.toBeInTheDocument()
    expect(within(result).queryByRole('link')).not.toBeInTheDocument()
  })

  it('写しの行を指さない根拠（タイムラインの項目など）は、時刻の前後を開くリンクのまま。時刻が無ければ文字だけ', async () => {
    const result = await show([evidence('T1', 'timeline_item', 'event:1'), evidence('T2', 'timeline_item', 'metric:1', null)])
    expect(within(result).getAllByRole('link')).toHaveLength(1)
    expect(within(result).getByRole('link', { name: '根拠 根拠T1 をタイムラインで見る' })).toHaveAttribute('href', expect.stringMatching(/^#\/timeline/))
    expect(result).toHaveTextContent('根拠T2')
    expect(result).not.toHaveTextContent('紐付けを外した行）')
    expect(result).toHaveTextContent('根拠のリンクは、この画面の紐付けた行へ移ります。')
  })

  it('文を開いた後で紐付けを外すと、その根拠は「紐付けを外した行」に変わる', async () => {
    lists = [json({ items: [summary(1)] })]
    texts = [text(1, [evidence('E1', 'incident_event', 1)])]
    deletes = [json(null, 204)]
    detail = json({ ...DETAIL, events: [] })
    render(<Tree role="operator" />)
    await openFirst()
    await screen.findByRole('button', { name: '根拠 根拠E1 の行へ移る' })
    fireEvent.click(within(document.getElementById(`incident-${INCIDENT_ID}-event-1`)!).getByRole('button', { name: '外す' }))
    await answerConfirm('紐付けを外す')
    expect(await screen.findByText('根拠E1（紐付けを外した行）')).toBeInTheDocument()
  })
})

describe('保存した文の削除（計画書 13.13。admin だけ）', () => {
  const removeRow = async (id: number, answer = '削除する') => {
    const target = button(new RegExp(`^削除: 調査の要約・生成 .+（作成者${id}）$`))
    target.focus()
    fireEvent.click(target)
    return answerConfirm(answer, '保存した要約の削除')
  }
  const start = async (ids: number[], role: Role = 'admin') => {
    lists = [json({ items: ids.map(summary) })]
    render(<Tree role={role} />)
    await screen.findByRole('list', { name: '保存した要約' })
  }

  it('operator には出さない', async () => {
    await start([1], 'operator')
    expect(within(section()!).queryByRole('button', { name: /^削除/ })).not.toBeInTheDocument()
  })

  it('確かめてから消し、次の行（無ければ前の行、最後は見出し）へフォーカスを移す。0 件でも区画は残す', async () => {
    await start([3, 2, 1])
    deletes = [json(null, 204), json(null, 204), json(null, 204)]
    lists = [json({ items: [3, 1].map(summary) }), json({ items: [summary(3)] }), json({ items: [] })]
    const dialog = await removeRow(2)
    expect(dialog).toHaveTextContent('経過や要約欄に写した文は残ります。')
    expect(dialog).toHaveTextContent('（作成者2）')
    await waitFor(() => expect(button(/^文を開く.+（作成者1）$/)).toHaveFocus())
    expect(screen.getByText('保存した要約を削除しました。')).toHaveAttribute('role', 'status')
    expect(callsTo(`${LIST}/2`, 'DELETE')).toHaveLength(1)
    await removeRow(1)
    await waitFor(() => expect(button(/^文を開く.+（作成者3）$/)).toHaveFocus())
    await removeRow(3)
    await waitFor(() => expect(screen.getByRole('heading', { name: '保存した要約' })).toHaveFocus())
    expect(await screen.findByText('保存した要約はありません。')).toBeInTheDocument()
  })

  it('キャンセルしたら消さない', async () => {
    await start([1])
    await removeRow(1, 'キャンセル')
    expect(callsTo(`${LIST}/1`, 'DELETE')).toHaveLength(0)
  })

  it('待つ間に移ったフォーカスを奪わず、二度押しでも 1 回だけ送る', async () => {
    await start([2, 1], 'admin')
    const wait = deferred()
    deletes = [wait.promise]
    lists = [json({ items: [summary(1)] })]
    await removeRow(2)
    const busy = await screen.findByRole('button', { name: /^削除中…/ })
    fireEvent.click(busy)
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    const note = screen.getByRole('textbox', { name: 'メモ' })
    note.focus()
    await wait.resolve(json(null, 204))
    await screen.findByText('保存した要約を削除しました。')
    expect(note).toHaveFocus()
    expect(calls.filter(({ method }) => method === 'DELETE')).toHaveLength(1)
  })

  it('先に消されていたら（404）そう知らせて行を外す', async () => {
    await start([1])
    deletes = [json({ detail: '生成した文が見つかりません' }, 404)]
    lists = [json({ items: [] })]
    await removeRow(1)
    expect(await screen.findByText('すでに削除されていました。')).toBeInTheDocument()
    expect(onMissing).not.toHaveBeenCalled()
  })

  it('インシデントが消えていたら（404）一覧へ戻す', async () => {
    await start([1])
    deletes = [json({ detail: 'Incident not found' }, 404)]
    await removeRow(1)
    await waitFor(() => expect(onMissing).toHaveBeenCalled())
  })

  it('通信が切れたら、反映されたかは分からないと出し、一覧を読み直す', async () => {
    await start([2, 1])
    deletes = [new TypeError('Failed to fetch')]
    lists = [json({ items: [summary(1)] })]
    await removeRow(2)
    expect(await screen.findByRole('alert')).toHaveTextContent('操作が反映されたかはわかりません')
    await waitFor(() => expect(screen.getAllByRole('button', { name: /^文を開く/ })).toHaveLength(1))
  })
})

describe('文を写す（計画書 5.5・6.3。operator 以上）', () => {
  const ENTRIES = `/api/incidents/${INCIDENT_ID}/entries`
  const PERIOD = '期間のまとめ\n- 接続が切れました。\n- 2 件目の文。'
  const SUSPECTS = '疑う点\n1. 管理ネットワークの断を疑います。'
  const FULL = (id: number) => json({
    ...GENERATED, ...summary(id), dropped_sentences: undefined,
    body: {
      period_summary: [{ text: '接続が切れました。', refs: ['E1'] }, { text: '2 件目の文。', refs: ['E1'] }],
      suspects: [{ text: '管理ネットワークの断を疑います。', refs: ['E1'] }], next_checks: [],
    },
  })
  const entry = (id: number, body: string, author = 'anonymous') => ({
    id, incident_id: INCIDENT_ID, kind: 'llm', body, author, created_at: AT, deleted_by: null, deleted_at: null,
  })
  const start = async (role: Role = 'operator', ids = [1], initial = DETAIL) => {
    lists = [json({ items: ids.map(summary) })]
    texts = ids.map(FULL)
    const view = render(<Tree role={role} initial={initial} />)
    for (const id of ids) {
      fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^文を開く.+（作成者${id}）$`) }))
      await waitFor(() => expect(callsTo(`${LIST}/${id}`)).toHaveLength(1))
    }
    await waitFor(() => expect(screen.getAllByRole('region', { name: 'LLM の文（調査の要約）' })).toHaveLength(ids.length))
    return view
  }
  const toEntry = (label = '期間のまとめ', nth = 0) => fireEvent.click(screen.getAllByRole('button', { name: `${label}を経過の入力欄へ入れる` })[nth])
  const toSummary = (label = '期間のまとめ') => fireEvent.click(button(`${label}を要約欄へ入れる`))
  const copyField = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: '経過に写す文' })
  const submit = () => {
    const target = button('経過へ写す')
    target.focus()
    fireEvent.click(target)
  }

  it('viewer には出さず、文の無い区画にも出さない', async () => {
    const view = await start('viewer')
    expect(screen.queryByRole('button', { name: /へ入れる$/ })).not.toBeInTheDocument()
    view.unmount()
    calls = []
    await start()
    expect(screen.getAllByRole('button', { name: /へ入れる$/ })).toHaveLength(4)
  })

  it('経過の入力欄へ入れるだけでは保存せず、直してから写すと llm_text_id を添えて送り、写した行へ移る', async () => {
    await start()
    toEntry()
    expect(copyField()).toHaveValue(PERIOD)
    expect(copyField()).toHaveFocus()
    toEntry('疑う点')
    expect(copyField()).toHaveValue(`${PERIOD}\n\n${SUSPECTS}`)
    expect(calls.filter(({ method }) => method !== 'GET')).toHaveLength(0)
    fireEvent.change(copyField(), { target: { value: '直した文' } })
    posts = [json(entry(9, '直した文'), 201)]
    detail = json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, '直した文')] })
    submit()
    const row = (await screen.findByText('直した文', { selector: 'p' })).closest('li')!
    expect(callsTo(ENTRIES, 'POST').map(({ body }) => body)).toEqual([{ body: '直した文', llm_text_id: 1 }])
    expect(within(row).getByText('LLM の文（写し）')).toBeInTheDocument()
    await waitFor(() => expect(row).toHaveFocus())
    expect(screen.queryByRole('textbox', { name: '経過に写す文' })).not.toBeInTheDocument()
    expect(screen.getByText('経過へ写しました。')).toHaveAttribute('role', 'status')
  })

  it('手で書いているメモには混ぜず、メモは印なしのまま送る', async () => {
    await start()
    fireEvent.change(screen.getByRole('textbox', { name: 'メモ' }), { target: { value: '手書き' } })
    toEntry()
    expect(screen.getByRole('textbox', { name: 'メモ' })).toHaveValue('手書き')
    posts = [json({ ...entry(9, '手書き'), kind: 'note' }, 201)]
    fireEvent.click(button('メモを追加'))
    await waitFor(() => expect(callsTo(ENTRIES, 'POST').map(({ body }) => body)).toEqual([{ body: '手書き' }]))
    expect(copyField()).toHaveValue(PERIOD)
  })

  it('別の文を入れるときは、写しかけの文を破棄してよいかを確かめる', async () => {
    await start('operator', [2, 1])
    toEntry()
    fireEvent.change(copyField(), { target: { value: '書きかけ' } })
    toEntry('疑う点', 1)
    await answerConfirm('キャンセル')
    expect(copyField()).toHaveValue('書きかけ')
    toEntry('疑う点', 1)
    await answerConfirm('破棄して入れ替える')
    expect(copyField()).toHaveValue(SUSPECTS)
    posts = [json(entry(9, SUSPECTS), 201)]
    submit()
    await waitFor(() => expect(callsTo(ENTRIES, 'POST')[0]?.body).toEqual({ body: SUSPECTS, llm_text_id: 1 }))
  })

  it('4,000 字までは写せ、超えたら切らずに保存を止めて、超えた字数を出す', async () => {
    await start()
    toEntry()
    fireEvent.change(copyField(), { target: { value: 'あ'.repeat(4001) } })
    expect(copyField().value).toHaveLength(4001)
    expect(copyField()).toHaveAccessibleDescription(/上限（4,000 字）を 1 字超えているため、保存できません。/)
    expect(button('経過へ写す')).toBeDisabled()
    fireEvent.submit(copyField().closest('form')!)
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(0)
    fireEvent.change(copyField(), { target: { value: 'あ'.repeat(4000) } })
    expect(copyField()).toHaveAccessibleDescription(/残り 0 字/)
    expect(button('経過へ写す')).toBeEnabled()
  })

  it('描画の前に 2 回押しても 1 回だけ送り、待つ間に移ったフォーカスを奪わない', async () => {
    await start()
    toEntry()
    const wait = deferred()
    posts = [wait.promise]
    detail = json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })
    const target = button('経過へ写す')
    await act(async () => { target.click(); target.click() })
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
    const other = button('一覧を読み直す')
    other.focus()
    await wait.resolve(json(entry(9, PERIOD), 201))
    await waitFor(() => expect(document.getElementById(`incident-${INCIDENT_ID}-entry-9`)).toBeInTheDocument())
    expect(screen.queryByRole('textbox', { name: '経過に写す文' })).not.toBeInTheDocument()
    expect(other).toHaveFocus()
  })

  it('元の文が消えていたら（404）、詳細から追い出さずに書きかけを残し、一覧を読み直す', async () => {
    await start()
    toEntry()
    posts = [new Response(JSON.stringify({ detail: '生成した文が見つかりません' }), {
      status: 404, headers: { 'Content-Type': 'application/json', 'X-VEA-Error-Code': 'incident_llm_text_not_found' },
    })]
    lists = [json({ items: [] })]
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('写す元の文が見つかりません。')
    expect(copyField()).toHaveValue(PERIOD)
    expect(onMissing).not.toHaveBeenCalled()
    expect(await screen.findByText('保存した要約はありません。')).toBeInTheDocument()
  })

  it('上限（409）なら理由を出して書きかけを残し、インシデントが消えていたら（404）一覧へ戻す', async () => {
    await start()
    toEntry()
    posts = [new Response('{}', { status: 409, headers: { 'X-VEA-Error-Code': 'incident_entry_limit' } }), json({ detail: 'Incident not found' }, 404)]
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('メモが上限に達しました')
    submit()
    await waitFor(() => expect(onMissing).toHaveBeenCalled())
  })

  it.each([
    ['見つかれば写せたとする', [entry(9, PERIOD)], true],
    ['ほかの人の同じ文は自分のものとしない', [entry(9, PERIOD, 'ほかの人')], false],
    ['無ければ書きかけを残し、確かめるよう案内する', [], false],
  ])('応答が届かなければ経過を読み直して探す: %s', async (_name, added, found) => {
    await start()
    toEntry()
    posts = [new TypeError('Failed to fetch')]
    detail = json({ ...DETAIL, entries: [...DETAIL.entries, ...added] })
    submit()
    if (found) {
      await waitFor(() => expect(document.getElementById(`incident-${INCIDENT_ID}-entry-9`)).toHaveFocus())
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    } else {
      expect(await screen.findByRole('alert')).toHaveTextContent('写せたかを確かめられませんでした。')
      expect(copyField()).toHaveValue(PERIOD)
    }
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
  })

  it('応答が切れた後に保存が終わっていたら、押し直しても送らず、保存された行へ移る', async () => {
    await start()
    toEntry()
    posts = [new TypeError('Failed to fetch')]
    details = [json(DETAIL), json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })]
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('もう一度「経過へ写す」を押すと、先に経過を確かめ')
    submit()
    await waitFor(() => expect(document.getElementById(`incident-${INCIDENT_ID}-entry-9`)).toHaveFocus())
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
    expect(screen.getByText('前に送った文が、経過に保存されていました。')).toHaveAttribute('role', 'status')
  })

  it('やめて同じ文を入れ直しても、前の写しを確かめてから送る', async () => {
    await start()
    toEntry()
    posts = [new TypeError('Failed to fetch')]
    details = [json(DETAIL), json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })]
    submit()
    await screen.findByRole('alert')
    fireEvent.click(button('写すのをやめる'))
    toEntry()
    submit()
    await screen.findByText('前に送った文が、経過に保存されていました。')
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
  })

  it('押し直したときも行が無ければ送る。経過を読めなければ送らない', async () => {
    await start()
    toEntry()
    posts = [new TypeError('Failed to fetch'), json(entry(9, PERIOD), 201)]
    details = [json(DETAIL), json({ detail: '落ちた' }, 500), json(DETAIL), json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })]
    submit()
    await screen.findByRole('alert')
    submit()
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('確かめられないため、送りませんでした。'))
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
    submit()
    await waitFor(() => expect(document.getElementById(`incident-${INCIDENT_ID}-entry-9`)).toHaveFocus())
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(2)
  })

  it('直してから押し直し、直す前の文が保存されていたら、直した文は送らずに残して知らせる', async () => {
    await start()
    toEntry()
    posts = [new TypeError('Failed to fetch'), json(entry(10, '直した文'), 201)]
    details = [json(DETAIL), json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })]
    submit()
    await screen.findByRole('alert')
    fireEvent.change(copyField(), { target: { value: '直した文' } })
    submit()
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('直す前の文が、経過に保存されていました。'))
    expect(copyField()).toHaveValue('直した文')
    expect(callsTo(ENTRIES, 'POST')).toHaveLength(1)
    submit()
    await waitFor(() => expect(callsTo(ENTRIES, 'POST')).toHaveLength(2))
  })

  it.each([
    ['送る前からあった自分の同じ文', [...DETAIL.entries, entry(8, PERIOD)], []],
    ['後から足された、印の無い同じ文', DETAIL.entries, [{ ...entry(9, PERIOD), kind: 'note' as const }]],
  ])('%s は、写した行としない', async (_name, had, added) => {
    await start('operator', [1], { ...DETAIL, entries: had as IncidentDetail['entries'] })
    toEntry()
    posts = [new TypeError('Failed to fetch')]
    details = [json({ ...DETAIL, entries: [...had, ...added] })]
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('写せたかを確かめられませんでした。')
  })

  it('符号の無い 5xx は不確かとして経過を探し、符号のある失敗では探さない', async () => {
    await start()
    toEntry()
    posts = [json({ detail: 'x' }, 502)]
    details = [json({ ...DETAIL, entries: [...DETAIL.entries, entry(9, PERIOD)] })]
    submit()
    await waitFor(() => expect(document.getElementById(`incident-${INCIDENT_ID}-entry-9`)).toHaveFocus())
    toEntry('疑う点')
    calls = []
    posts = [json({ detail: '形が違う' }, 422)]
    submit()
    await screen.findByRole('alert')
    expect(callsTo(`/api/incidents/${INCIDENT_ID}`)).toHaveLength(0)
  })

  it.each([
    ['写した後', () => json(entry(9, PERIOD), 201), '経過へ写しました。最新の経過を読み込めませんでした。'],
    ['応答が切れた後', () => new TypeError('Failed to fetch'), '経過も読み直せませんでした。'],
  ])('%sの読み直しが返らなくても、30 秒で諦めて操作を戻す', async (_name, reply, message) => {
    await start()
    toEntry()
    const controllers: AbortController[] = []
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockImplementation(() => {
      controllers.push(new AbortController())
      return controllers.at(-1)!.signal
    })
    posts = [reply()]
    details = ['hang']
    submit()
    await waitFor(() => expect(timeout.mock.calls).toEqual([[30_000], [30_000]]))
    expect(screen.getByRole('textbox', { name: 'メモ' })).toBeDisabled()
    await act(async () => controllers[1].abort(new DOMException('signal timed out', 'TimeoutError')))
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(screen.getByRole('textbox', { name: 'メモ' })).toBeEnabled()
    expect(button('編集')).toBeEnabled()
    const cancel = screen.queryByRole('button', { name: '写すのをやめる' })
    if (cancel) {
      fireEvent.click(cancel)
      expect(screen.queryByRole('textbox', { name: '経過に写す文' })).not.toBeInTheDocument()
    }
    timeout.mockRestore()
  })

  it('写した後の読み直しでインシデントが消えていたら（404）、一覧へ戻す', async () => {
    await start()
    toEntry()
    posts = [json(entry(9, PERIOD), 201)]
    details = [json({ detail: 'Incident not found' }, 404)]
    submit()
    await waitFor(() => expect(onMissing).toHaveBeenCalled())
  })

  it('書き込みの間は、写す操作もやめる操作も効かない', async () => {
    await start()
    toEntry()
    const wait = deferred()
    posts = [wait.promise]
    submit()
    toEntry('疑う点')
    toSummary()
    fireEvent.click(button('写すのをやめる'))
    expect(copyField()).toHaveValue(PERIOD)
    expect(screen.queryByRole('textbox', { name: '要約' })).not.toBeInTheDocument()
    await wait.resolve(json(entry(9, PERIOD), 201))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: '経過に写す文' })).not.toBeInTheDocument())
  })

  it('やめると欄を閉じ、経過の見出しへ移る', async () => {
    await start()
    toEntry()
    fireEvent.click(button('写すのをやめる'))
    expect(screen.queryByRole('textbox', { name: '経過に写す文' })).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '経過' })).toHaveFocus()
  })

  const summaryField = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: '要約' })
  it('要約欄へは、編集を開いて今の要約の末尾に足すだけで保存しない。保存は revision 付きの PATCH', async () => {
    await start()
    toSummary()
    const expected = `${DETAIL.summary}\n\n${PERIOD}`
    expect(summaryField()).toHaveValue(expected)
    expect(summaryField()).toHaveFocus()
    expect(calls.filter(({ method }) => method !== 'GET')).toHaveLength(0)
    patches = [json({ ...DETAIL, summary: expected })]
    fireEvent.click(button('保存'))
    await waitFor(() => expect(callsTo(`/api/incidents/${INCIDENT_ID}`, 'PATCH').map(({ body }) => body))
      .toEqual([{ revision: DETAIL.revision, summary: expected }]))
  })

  it('編集をキャンセルしたら、要約の欄に入れた知らせも消す', async () => {
    await start()
    toSummary()
    expect(screen.getByText(/^要約の欄に入れました/)).toBeInTheDocument()
    fireEvent.click(button('キャンセル'))
    expect(screen.queryByText(/^要約の欄に入れました/)).not.toBeInTheDocument()
  })

  it('編集中の下書きを上書きせず末尾に足し、ほかの人が先に変えていたら（409）既存の案内を出す', async () => {
    await start()
    fireEvent.click(button('編集'))
    fireEvent.change(screen.getByRole('textbox', { name: '件名' }), { target: { value: '直した件名' } })
    fireEvent.change(summaryField(), { target: { value: '書きかけ' } })
    toSummary()
    toSummary('疑う点')
    expect(summaryField()).toHaveValue(`書きかけ\n\n${PERIOD}\n\n${SUSPECTS}`)
    expect(screen.getByRole('textbox', { name: '件名' })).toHaveValue('直した件名')
    patches = [new Response('{}', { status: 409, headers: { 'X-VEA-Error-Code': 'incident_stale' } })]
    fireEvent.click(button('保存'))
    expect(await screen.findByRole('alert')).toHaveTextContent('ほかの人が更新しました')
    expect(summaryField().value).toContain('書きかけ')
  })

  it('要約欄はちょうど 20,000 字まで保存できる', async () => {
    await start()
    fireEvent.click(button('編集'))
    fireEvent.change(summaryField(), { target: { value: 'あ'.repeat(20_000) } })
    expect(summaryField()).toHaveAccessibleDescription('残り 0 字')
    patches = [json({ ...DETAIL, summary: 'あ'.repeat(20_000) })]
    fireEvent.click(button('保存'))
    await waitFor(() => expect(callsTo(`/api/incidents/${INCIDENT_ID}`, 'PATCH')).toHaveLength(1))
  })

  it('要約欄が 20,000 字を超えたら、切らずに保存を止める', async () => {
    await start('operator', [1], { ...DETAIL, summary: 'あ'.repeat(19_990) })
    toSummary()
    expect(summaryField().value.length).toBeGreaterThan(20_000)
    expect(summaryField()).toHaveAccessibleDescription(/字超えているため、保存できません。/)
    expect(button('保存')).toBeDisabled()
    fireEvent.submit(summaryField().closest('form')!)
    await settle()
    expect(callsTo(`/api/incidents/${INCIDENT_ID}`, 'PATCH')).toHaveLength(0)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('写しかけの文があれば、一覧へ戻る前に破棄を確かめる対象（下書き）にする', async () => {
    await start()
    expect(draftHandle.current!.hasDraft()).toBe(false)
    toEntry()
    expect(draftHandle.current!.hasDraft()).toBe(true)
    fireEvent.click(button('写すのをやめる'))
    expect(draftHandle.current!.hasDraft()).toBe(false)
  })
})

describe('「一覧を読み直す」と詳細の読み直し', () => {
  const panel = (active = true) => (
    <AuthContext.Provider value={{ me: { ...AUTH_DISABLED_ME, role: 'admin' }, hasRole: () => true, logout: vi.fn(), refresh: vi.fn() }}>
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <IncidentsPanel active={active} canRunDiagnostics={false} onOpenSnapshot={vi.fn()} />
      </TimeZoneContext.Provider>
    </AuthContext.Provider>
  )
  const changed = () => json({ ...DETAIL, events: [] })
  const start = async () => {
    window.history.replaceState(null, '', `#/incidents/${INCIDENT_ID}`)
    lists = [json({ items: [summary(1)] }), json({ items: [summary(1)] })]
    render(panel())
    await screen.findByRole('list', { name: '保存した要約' })
  }
  const press = async () => {
    fireEvent.click(button('一覧を読み直す'))
    await screen.findByText('一覧を読み直しました（1 件）。')
  }
  afterEach(() => window.history.replaceState(null, '', '#/'))

  it('詳細の応答が返らなくても、要約とメモの欄を止めない', async () => {
    await start()
    fireEvent.click(button('編集'))
    details = [deferred().promise]
    await press()
    expect(callsTo(`/api/incidents/${INCIDENT_ID}`)).toHaveLength(2)
    expect(screen.getByRole('textbox', { name: '要約' })).toBeEnabled()
    expect(screen.getByRole('textbox', { name: 'メモ' })).toBeEnabled()
  })

  it('読み直した詳細を出す。編集の下書きがあれば、下書きと revision は残す', async () => {
    await start()
    fireEvent.click(button('編集'))
    fireEvent.change(screen.getByRole('textbox', { name: '要約' }), { target: { value: '書きかけ' } })
    details = [json({ ...DETAIL, events: [], summary: 'ほかの人の要約', revision: '99999999-9999-4999-8999-999999999999' })]
    await press()
    expect(await screen.findByText('紐付けたイベントはありません。')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '要約' })).toHaveValue('書きかけ')
    patches = [json(DETAIL)]
    fireEvent.click(button('保存'))
    await waitFor(() => expect(calls.find(({ method }) => method === 'PATCH')?.body).toMatchObject({ revision: DETAIL.revision }))
  })

  it('読み直しの間に書き込みがあれば、遅れて届いた詳細を捨てる', async () => {
    await start()
    const late = deferred()
    details = [late.promise]
    await press()
    fireEvent.change(screen.getByRole('textbox', { name: 'メモ' }), { target: { value: '新しいメモ' } })
    const note = { ...DETAIL.entries[0], id: 9, body: '新しいメモ' }
    posts = [json(note, 201)]
    details = [json({ ...DETAIL, entries: [note] })]
    fireEvent.click(button('メモを追加'))
    await screen.findByText('新しいメモ', { selector: 'p' })
    await settle()
    await late.resolve(changed())
    await settle()
    expect(screen.getByText('新しいメモ', { selector: 'p' })).toBeInTheDocument()
    expect(screen.queryByText('紐付けたイベントはありません。')).not.toBeInTheDocument()
  })

  it('詳細を読めなければ、前の内容のままだと知らせる。30 秒で諦める', async () => {
    await start()
    const timeout = vi.spyOn(AbortSignal, 'timeout')
    details = [json({ detail: '落ちた' }, 500)]
    await press()
    expect(await screen.findByRole('alert')).toHaveTextContent('インシデントの詳細は読み直せませんでした。')
    expect(timeout.mock.calls).toEqual([[30_000], [30_000]])
    timeout.mockRestore()
  })

  it('消した行を、消す前に始まった読み直しの応答で戻さない', async () => {
    await start()
    const stale = deferred()
    lists = [stale.promise, json({ items: [] })]
    fireEvent.click(button('一覧を読み直す'))
    deletes = [json(null, 204)]
    fireEvent.click(button(/^削除: 調査の要約/))
    await answerConfirm('削除する', '保存した要約の削除')
    await screen.findByText('保存した要約はありません。')
    await stale.resolve(json({ items: [summary(1)] }))
    await settle()
    expect(screen.getByText('保存した要約はありません。')).toBeInTheDocument()
    expect(callsTo(LIST)).toHaveLength(3)
  })

  it('フォーカスを移せなかった行には、強調の印を残さない', () => {
    render(<Tree />)
    const id = incidentRowId(INCIDENT_ID, 'event', 1)
    const row = document.getElementById(id)!
    row.focus = vi.fn()
    revealIncidentRow(id)
    expect(row).not.toHaveAttribute('data-revealed')
  })
})
