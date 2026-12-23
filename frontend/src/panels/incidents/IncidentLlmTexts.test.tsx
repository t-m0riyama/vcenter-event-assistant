/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Role } from '../../api/schemas'
import type { IncidentDetail } from '../../api/schemas/incidents'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { answerConfirm } from '../../test/confirmDialog'
import { INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LOG_LINKS } from '../../test/incidentFixtures'
import { GENERATED } from '../../test/incidentLlmFixtures'
import { IncidentDetails } from './IncidentDetails'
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

type Reply = Response | Promise<Response> | Error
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
        <IncidentDetails incident={incident} active={active} canRunDiagnostics={false} onDiagnosticDialog={vi.fn()}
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
