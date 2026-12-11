import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ZodError } from 'zod'

import { ApiError, NetworkError } from '../../api'
import { INCIDENT_LLM_OLD_SERVER } from '../../api/incidentLlmTexts'
import type { Me } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { GENERATED, PREVIEW, VCENTER_ID } from '../../test/incidentLlmFixtures'
import { TimelineLlmSummary } from './TimelineLlmSummary'

/**
 * 応答が届かなかった生成の扱いの続き（Issue #555 の PR E2a の再レビュー）。探す要求の追い越し、時間切れ、
 * 読み直し・再ログインをまたいだ不確かな状態（sessionStorage）、余裕の 60 秒、選ばせる一覧の上限。
 */
const api = vi.hoisted(() => ({
  listIncidents: vi.fn(), previewIncidentLlmText: vi.fn(), generateIncidentLlmText: vi.fn(),
  listIncidentLlmTexts: vi.fn(), getIncidentLlmText: vi.fn(),
}))
vi.mock('../../api/incidents', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidents')>(),
  listIncidents: api.listIncidents,
}))
vi.mock('../../api/incidentLlmTexts', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidentLlmTexts')>(),
  previewIncidentLlmText: api.previewIncidentLlmText,
  generateIncidentLlmText: api.generateIncidentLlmText,
  listIncidentLlmTexts: api.listIncidentLlmTexts,
  getIncidentLlmText: api.getIncidentLlmText,
}))

const SEND = { name: 'LLM に送る' }
const CONFIRM = { name: '送る内容を確かめる' }
const AGAIN = { name: '見つからないので、もう一度送る準備をする' }
const CHECK = { name: '保存されたかを確かめる' }
const SELECT = { name: 'インシデント' }
const CHOICE = { name: /^この文を開く/ }
const ALICE: Me = {
  ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice-name', display_name: 'アリスの表示名', realm: 'local', principal_id: '7:s1',
}
const ALICE_AGAIN: Me = { ...ALICE, principal_id: '7:s2' }
const BOB: Me = { ...ALICE, username: 'bob-name', display_name: null, principal_id: '8:s3' }
const SUMMARY = { ...GENERATED, body: undefined, evidence: undefined, dropped_sentences: undefined }
const OTHER_ID = '99999999-9999-4999-8999-999999999999'
const LIST = {
  ...INCIDENT_LIST, total: 2,
  items: [...INCIDENT_LIST.items, { ...INCIDENT_LIST.items[0], id: OTHER_ID, title: '別のインシデント' }],
}
const LOST = () => new NetworkError(new TypeError('Failed to fetch'), true)
/** 設定の時間切れ 120 秒に余裕の 60 秒を足した、サーバーの生成が終わるはずの時刻（送ってから）。 */
const DEADLINE_MS = 180_000
const fresh = () => {
  const server = Date.now()
  return { ...PREVIEW, server_time: new Date(server).toISOString(), expires_at: new Date(server + 15 * 60_000).toISOString() }
}
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => { resolve = res })
  return { promise, resolve }
}
/** 中止の signal に従い、それまで返らない要求（本物の fetch と同じく、中止されたら理由で失敗する）。 */
const hang = (_incident: string, ...rest: unknown[]) => new Promise((_resolve, reject) => {
  const signal = rest.find((arg): arg is AbortSignal => arg instanceof AbortSignal)
  signal?.addEventListener('abort', () => reject(signal.reason), { once: true })
})
/** ALICE が生成した、送ったプレビューと条件の合う文（生成した人は表示名と利用者名）。 */
const ALICE_ACTOR = 'アリスの表示名（alice-name）'
const match = (id: number, at: string) => ({ ...SUMMARY, id, generated_at: at, generated_by: ALICE_ACTOR })

function ui(me: Me, incidentsRevision = 0) {
  return (
    <AuthContext.Provider value={{ me, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      <TimelineLlmSummary vcenters={[{ id: VCENTER_ID, name: 'vc-main' }]} timeoutSeconds={120} incidentsRevision={incidentsRevision} />
    </AuthContext.Provider>
  )
}

async function selectIncident(me: Me) {
  const view = render(ui(me))
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', SELECT), { target: { value: INCIDENT_ID } })
  return view
}

async function renderWithPreview(me: Me = ALICE) {
  const view = await selectIncident(me)
  vi.useFakeTimers()
  api.previewIncidentLlmText.mockImplementation(async () => fresh())
  fireEvent.click(screen.getByRole('button', CONFIRM))
  await advance(0)
  return view
}

async function sendAndLose() {
  api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
  fireEvent.click(screen.getByRole('button', SEND))
  await advance(0)
}

const searches = () => api.listIncidentLlmTexts.mock.calls.length
const againEnabled = () => !(screen.getByRole('button', AGAIN) as HTMLButtonElement).disabled
const box = () => screen.getByText(/生成できたかは分かりません/).closest('[role="alert"]') as HTMLElement
/** ストレージの全体（テストの準備の代わりのストレージは `length` を持たないので、`key` が null になるまで読む）。 */
const storedText = () => {
  const lines: string[] = []
  for (let i = 0; sessionStorage.key(i) !== null; i += 1) {
    const key = sessionStorage.key(i)!
    lines.push(`${key}=${sessionStorage.getItem(key)}`)
  }
  return lines.join('\n')
}

describe('TimelineLlmSummary の応答が届かなかった生成の続き', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    api.listIncidents.mockResolvedValue(LIST)
    api.listIncidentLlmTexts.mockResolvedValue([])
    api.generateIncidentLlmText.mockResolvedValue(GENERATED)
    api.getIncidentLlmText.mockImplementation(async (_incident: string, id: number) => ({ ...GENERATED, id }))
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    sessionStorage.clear()
  })

  describe('探す要求の追い越し（止める指摘 1）', () => {
    it('時刻の直前に手で探している最中に時刻が来ても重ねて探さず、終わってから 1 回だけ探す。候補が 2 件なら選ばせ、送り直す準備はさせない（Q8・Q13）', async () => {
      await renderWithPreview()
      await sendAndLose()
      const slow = deferred<unknown[]>()
      api.listIncidentLlmTexts.mockReturnValueOnce(slow.promise)
      await advance(DEADLINE_MS - 1000)
      fireEvent.click(screen.getByRole('button', CHECK))
      const calls = searches()
      await advance(2000)
      expect(searches()).toBe(calls)
      expect(screen.getByRole('button', { name: '探しています…' })).toBeDisabled()
      api.listIncidentLlmTexts.mockResolvedValueOnce([
        match(12, '2026-03-22T01:07:00Z'), match(11, '2026-03-22T01:06:00Z'),
      ])
      // 時刻の前に始めた手の探索は空で返る。この結果では送り直す準備をさせない。
      await act(async () => slow.resolve([]))
      await advance(0)
      expect(searches()).toBe(calls + 1)
      expect(screen.getAllByRole('button', CHOICE)).toHaveLength(2)
      expect(againEnabled()).toBe(false)
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls + 1)
    })

    it('時刻の前に始めた探索が時刻の後に空で返っても、送り直す準備はさせない（過ぎたかは要求を出す前の時刻で決める）', async () => {
      await renderWithPreview()
      await sendAndLose()
      const slow = deferred<unknown[]>()
      api.listIncidentLlmTexts.mockReturnValueOnce(slow.promise)
      await advance(DEADLINE_MS - 1000)
      fireEvent.click(screen.getByRole('button', CHECK))
      // 自動の探索（後追いの 1 回）も返らないようにして、手の探索の結果だけを見る。
      const late = deferred<unknown[]>()
      api.listIncidentLlmTexts.mockReturnValueOnce(late.promise)
      await advance(2000)
      await act(async () => slow.resolve([]))
      await advance(0)
      expect(againEnabled()).toBe(false)
      // 後追いの 1 回を探している間も、時刻を過ぎた旨のまま（古い結果で戻さない）、送り直す準備の注意は時刻の前の空の文のまま。
      expect(box()).toHaveTextContent('サーバーの生成が終わるはずの時刻を過ぎました。')
      expect(box()).toHaveTextContent('生成が終わるはずの時刻を過ぎてから探して見つからなかったときに、もう一度送る準備ができます。')
      const calls = searches()
      await act(async () => late.resolve([]))
      await advance(0)
      expect(againEnabled()).toBe(true)
      // 古い結果で「時刻を過ぎた」を戻すと、時刻のタイマーがもう一度立ち、余計に探す。
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls)
    })

    it('余裕の 60 秒: 終わるはずの時刻の 1 秒前では自動で探さず送り直す準備もできない。時刻になると探し、無ければできる（X10）', async () => {
      await renderWithPreview()
      await sendAndLose()
      const calls = searches()
      await advance(DEADLINE_MS - 1000)
      expect(searches()).toBe(calls)
      expect(againEnabled()).toBe(false)
      await advance(1000)
      expect(searches()).toBe(calls + 1)
      expect(againEnabled()).toBe(true)
      // 時刻を過ぎた後の注意は、2 回分の費用と枠（X18）。
      expect(box()).toHaveTextContent('LLM の費用と回数の枠（チャットと同じ 1 分あたりの枠）を 2 回分使うことがあります')
    })

    it('部品を外したら、自動で探すタイマーも止まる（X9）', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      const calls = searches()
      view.unmount()
      await advance(DEADLINE_MS * 2)
      expect(searches()).toBe(calls)
    })
  })

  describe('時間切れ（指摘 2）', () => {
    beforeEach(() => {
      // 偽の時計は AbortSignal.timeout を進めないので、同じ理由（TimeoutError）で中止する setTimeout の版に替える。
      vi.spyOn(AbortSignal, 'timeout').mockImplementation((ms: number) => {
        const controller = new AbortController()
        setTimeout(() => controller.abort(new DOMException('signal timed out', 'TimeoutError')), ms)
        return controller.signal
      })
    })
    it('探す要求が 30 秒返らなければ止め、選択を戻し、送り直す準備はさせない（Q6）', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockImplementationOnce(hang)
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(29_000)
      expect(screen.getByRole('combobox', SELECT)).toBeDisabled()
      await advance(1500)
      expect(screen.getByRole('combobox', SELECT)).toBeEnabled()
      expect(box()).toHaveTextContent('保存した文の一覧を読めませんでした。30 秒以内に応答がありませんでした。')
      expect(againEnabled()).toBe(false)
    })

    it('画面の時間切れ（180 秒）で不確かになったときは待たずに 1 回だけ探し、無ければ送り直す準備ができる（Q1）', async () => {
      await renderWithPreview()
      api.generateIncidentLlmText.mockImplementationOnce(hang)
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      const calls = searches()
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls + 1)
      expect(box()).toHaveTextContent('サーバーの生成が終わるはずの時刻を過ぎました。')
      expect(box()).not.toHaveTextContent('最大 180 秒')
      expect(againEnabled()).toBe(true)
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls + 1)
    })

    it('送る前の一覧の読み込みが 30 秒返らなければ送らない', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockImplementationOnce(hang)
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(30_500)
      expect(screen.getByRole('alert')).toHaveTextContent('保存した文の一覧を読めないため、送りませんでした。30 秒以内に応答がありませんでした。')
      expect(api.generateIncidentLlmText).not.toHaveBeenCalled()
      expect(screen.getByRole('button', SEND)).toBeEnabled()
    })

    it('見つけた文を読む要求が 30 秒返らなければ止め、選択を戻す', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([match(31, '2026-03-22T01:06:00Z')])
      api.getIncidentLlmText.mockImplementationOnce(hang)
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(30_500)
      expect(screen.getByRole('combobox', SELECT)).toBeEnabled()
      expect(box()).toHaveTextContent('30 秒以内に応答がありませんでした。')
    })
  })

  describe('読み直し・再ログインをまたぐ（指摘 3）', () => {
    it('部品を付け直しても（ページの読み直し・再ログイン）、同じ利用者なら箱が戻り、作れないまま同じ規則で探せる（Q4）', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      vi.useRealTimers()
      api.listIncidentLlmTexts.mockResolvedValue([])
      await selectIncident(ALICE_AGAIN)
      expect(await screen.findByText(/生成できたかは分かりません/)).toBeInTheDocument()
      expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
      expect(againEnabled()).toBe(false)
    })

    it('戻した後に時刻を過ぎて探して無ければ、送り直す準備ができる。見つけたら消す', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      vi.useRealTimers()
      // 読み直す前に、生成が終わるはずの時刻を過ぎていた（本物の時計に戻すので、残した時刻を 1 秒前にする）。
      const key = sessionStorage.key(0)!
      const saved = JSON.parse(sessionStorage.getItem(key)!) as { deadline: number }
      sessionStorage.setItem(key, JSON.stringify({ ...saved, deadline: Date.now() - 1000 }))
      api.listIncidentLlmTexts.mockResolvedValue([])
      await selectIncident(ALICE)
      const again = await screen.findByRole('button', AGAIN)
      await vi.waitFor(() => expect(again).toBeEnabled())
      fireEvent.click(again)
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
      expect(storedText()).toBe('')
    })

    it('別の利用者には出さない', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      vi.useRealTimers()
      await selectIncident(BOB)
      expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    })

    it('ストレージには名前・文・対応表を置かない', async () => {
      const view = await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([{ ...SUMMARY, id: 3, generated_by: 'someone-name' }])
        .mockResolvedValueOnce([match(41, '2026-03-22T01:06:00Z'), match(42, '2026-03-22T01:07:00Z')])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(screen.getAllByRole('button', CHOICE)).toHaveLength(2)
      const stored = storedText()
      expect(stored).not.toBe('')
      for (const secret of ['alice-name', 'アリスの表示名', 'someone-name', ALICE_ACTOR, GENERATED.generated_by, PREVIEW.token_map[0].original, INCIDENT_TITLE]) {
        expect(stored).not.toContain(secret)
      }
      view.unmount()
    })

    it.each([
      ['壊れた値', () => '{"broken'],
      ['24 時間より前の値', (value: string) => {
        const parsed = JSON.parse(value) as { sent_at: number; deadline: number }
        return JSON.stringify({ ...parsed, sent_at: parsed.sent_at - 25 * 3600_000, deadline: parsed.deadline - 25 * 3600_000 })
      }],
    ])('%sは捨てる', async (_label, rewrite) => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      vi.useRealTimers()
      const key = sessionStorage.key(0)!
      sessionStorage.setItem(key, rewrite(sessionStorage.getItem(key)!))
      await selectIncident(ALICE)
      expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
      expect(sessionStorage.getItem(key)).toBeNull()
    })

    it('ストレージが使えないときは今の動きのまま、読み直すと案内が消えることを箱に書く', async () => {
      vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new DOMException('quota', 'QuotaExceededError') })
      await renderWithPreview()
      await sendAndLose()
      expect(box()).toHaveTextContent('ページを読み直すとこの案内は消えます。その後に送ると二重に送ることがあります。')
      expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
    })

    it('認証が有効で利用者を見分けられない（古いサーバー）ときはストレージを使わない', async () => {
      await renderWithPreview({ ...ALICE, principal_id: null })
      await sendAndLose()
      expect(storedText()).toBe('')
      expect(box()).toHaveTextContent('ページを読み直すとこの案内は消えます。')
    })
  })

  describe('軽い指摘', () => {
    it('条件の合う文は古い順に 10 件まで出し、残りは「ほか N 件」を開くと出る', async () => {
      await renderWithPreview()
      const many = Array.from({ length: 13 }, (_, i) => match(100 + i, new Date(Date.parse('2026-03-22T01:00:00Z') + i * 60_000).toISOString()))
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([...many].reverse())
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(box()).toHaveTextContent('条件の合う文が 13 件あります。')
      const all = within(box()).getAllByRole('button', { ...CHOICE, hidden: true })
      const shown = all.filter((button) => button.closest('details') === null)
      expect(shown).toHaveLength(10)
      // すぐに見せるのは古い順の 10 件（一覧は新しい順で返る）。
      expect(shown[0]).toHaveTextContent(new RegExp(`生成 .*${ALICE_ACTOR}`))
      expect(all.map((button) => button.textContent)).toEqual([...all.map((button) => button.textContent)].sort())
      const more = within(box()).getByText('ほか 3 件')
      expect(more.closest('details')).not.toBeNull()
      expect(within(more.closest('details') as HTMLElement).getAllByRole('button', { ...CHOICE, hidden: true })).toHaveLength(3)
    })

    it('古いサーバー（指紋・サーバーの時刻を返さない）のプレビューでは、検査の細目ではなく決まった文を出す', async () => {
      await selectIncident(ALICE)
      api.previewIncidentLlmText.mockRejectedValueOnce(new ZodError([]))
      fireEvent.click(screen.getByRole('button', CONFIRM))
      expect(await screen.findByRole('alert')).toHaveTextContent(INCIDENT_LLM_OLD_SERVER)
    })

    it('古いサーバーの一覧（指紋が無い）では送らず、決まった文を出す', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockRejectedValueOnce(new ZodError([]))
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(screen.getByRole('alert')).toHaveTextContent(`保存した文の一覧を読めないため、送りませんでした。${INCIDENT_LLM_OLD_SERVER}`)
      expect(screen.getByRole('alert').textContent).not.toContain('[')
      expect(api.generateIncidentLlmText).not.toHaveBeenCalled()
    })

    it('認証が無効で 1 件見つけたときは、同じ内容から作られた文だと添える', async () => {
      await renderWithPreview(AUTH_DISABLED_ME)
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([{ ...SUMMARY, id: 77, generated_by: 'someone-else' }])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(screen.getByText(/応答は届きませんでしたが/)).toHaveTextContent('同じ内容から作られた文です')
    })

    it('送っている間にインシデントの一覧を読み直して送った先が消えても、選択を外さない（X20）', async () => {
      const view = await renderWithPreview()
      let finish!: (value: unknown) => void
      api.generateIncidentLlmText.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      api.listIncidents.mockResolvedValueOnce({ ...LIST, total: 1, items: [LIST.items[1]] })
      // 送っている間は読み直しのボタンを押せないので、呼ぶ側の知らせ（タイムラインからインシデントを作った）で読み直す。
      const calls = api.listIncidents.mock.calls.length
      view.rerender(ui(ALICE, 1))
      await advance(0)
      expect(api.listIncidents.mock.calls.length).toBe(calls + 1)
      // 選択を外していたら、応答が届かなかった旨の箱が出ず、二重に送る手前の状態を知らせられない。
      await act(async () => { finish(Promise.reject(LOST())) })
      await advance(0)
      expect(box()).toBeInTheDocument()
      expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
    })
  })

  describe('3 回目のレビュー', () => {
    /** 偽の時計のまま部品を付け直し、同じインシデントを選ぶ（ページの読み直し・再ログイン）。 */
    async function remount(me: Me) {
      const view = render(ui(me))
      await advance(0)
      fireEvent.change(screen.getByRole('combobox', SELECT), { target: { value: INCIDENT_ID } })
      await advance(0)
      return view
    }
    const rewriteStored = (patch: (value: Record<string, unknown>) => Record<string, unknown>) => {
      const key = sessionStorage.key(0)!
      sessionStorage.setItem(key, JSON.stringify(patch(JSON.parse(sessionStorage.getItem(key)!) as Record<string, unknown>)))
      return key
    }
    const sendHint = () => screen.getByRole('button', SEND).parentElement as HTMLElement
    const DOUBLE_SEND = 'この画面では送った後の案内をブラウザに残せないため、送った後にページを読み直すと案内が消え、二重に送ることがあります。'

    it('送っている最中に部品が外れても（読み直し・ログアウト）、送る前に残した値で箱が戻り、同じ規則で探す（R1）', async () => {
      const view = await renderWithPreview()
      api.generateIncidentLlmText.mockImplementationOnce(hang)
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(1000)
      expect(storedText()).not.toBe('')
      view.unmount()
      await remount(ALICE_AGAIN)
      expect(box()).toHaveTextContent('前に送った生成は、応答を受け取る前にこの画面が閉じられたか、応答が届かなかったため、生成できたかは分かりません。')
      expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
      expect(againEnabled()).toBe(false)
      const calls = searches()
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls + 1)
      expect(againEnabled()).toBe(true)
    })

    it.each([
      ['成功', () => Promise.resolve(GENERATED)],
      ['確かな失敗で確認を残す（429）', () => Promise.reject(new ApiError('x', 429, null, 15))],
      ['確かな失敗で作り直す（期限切れの 409）', () => Promise.reject(new ApiError('x', 409, 'preview_expired'))],
    ])('結果が確かなとき（%s）は、送る前に残した値を消す', async (_label, outcome) => {
      await renderWithPreview()
      const gate = deferred<void>()
      api.generateIncidentLlmText.mockImplementationOnce(() => gate.promise.then(outcome))
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(storedText()).not.toBe('')
      await act(async () => gate.resolve())
      await advance(0)
      expect(storedText()).toBe('')
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    })

    it('文は保存されたが応答を受け取る前にタブが落ちた（値が残った）ときは、戻した後の探索で見つかって解ける', async () => {
      const view = await renderWithPreview()
      api.generateIncidentLlmText.mockImplementationOnce(hang)
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      view.unmount()
      api.listIncidentLlmTexts.mockResolvedValue([match(51, '2026-03-22T01:06:00Z')])
      await remount(ALICE)
      await advance(DEADLINE_MS)
      expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
      expect(storedText()).toBe('')
      expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
    })

    it.each([
      ['ストレージに書けない', () => { vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new DOMException('quota', 'QuotaExceededError') }) }, ALICE],
      ['利用者を見分けられない（古いサーバー）', () => {}, { ...ALICE, principal_id: null }],
    ])('%sときは、送る前に、読み直すと二重に送ることがある旨を出す', async (_label, prepare, me) => {
      prepare()
      await renderWithPreview(me)
      expect(sendHint()).toHaveTextContent(DOUBLE_SEND)
    })

    it('ストレージに書けるときは、送る前の二重に送る注意を出さない', async () => {
      await renderWithPreview()
      expect(sendHint()).not.toHaveTextContent(DOUBLE_SEND)
      expect(storedText()).toBe('')
    })

    it('表示名が変わっても、利用者名で今回の文を見分ける（R12）', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      api.listIncidentLlmTexts.mockResolvedValue([match(41, '2026-03-22T01:06:00Z')])
      await remount({ ...ALICE, display_name: '新しい表示名' })
      await advance(DEADLINE_MS)
      expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
    })

    it('表示名が同じでも、利用者名が違う文は今回の文と見なさない', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([
        { ...SUMMARY, id: 61, generated_by: 'アリスの表示名（bob-name）' },
        { ...SUMMARY, id: 62, generated_by: 'xalice-name' },
        { ...SUMMARY, id: 63, generated_by: 'アリスの表示名（xalice-name）' },
      ])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(screen.queryByText(/保存した文が見つかりました/)).toBeNull()
      expect(screen.queryAllByRole('button', CHOICE)).toHaveLength(0)
      expect(box()).toHaveTextContent('まだ見つかりません。')
    })

    it('表示名の無い利用者の文（生成した人が利用者名だけ）も見分ける', async () => {
      await renderWithPreview(BOB)
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([{ ...SUMMARY, id: 64, generated_by: 'bob-name' }])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
    })

    it('送った時刻が 5 分より先の未来の値は捨てる（R3）', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      const far = Date.now() + 10 * 365 * 24 * 3600_000
      const key = rewriteStored((value) => ({ ...value, sent_at: far, deadline: far }))
      await remount(ALICE)
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
      expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
      expect(sessionStorage.getItem(key)).toBeNull()
    })

    it('送った時刻が 5 分以内の未来（端末の時計のずれ）の値は戻す', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      rewriteStored((value) => ({ ...value, sent_at: Date.now() + 4 * 60_000 }))
      await remount(ALICE)
      expect(box()).toBeInTheDocument()
    })

    it('生成が終わるはずの時刻は、送った時刻＋設定の時間切れ＋60 秒より先にしない（R3b）', async () => {
      const view = await renderWithPreview()
      await sendAndLose()
      view.unmount()
      rewriteStored((value) => ({ ...value, deadline: Date.now() + 10 * 365 * 24 * 3600_000 }))
      await remount(ALICE)
      expect(againEnabled()).toBe(false)
      const calls = searches()
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls + 1)
      expect(againEnabled()).toBe(true)
    })

    it('候補から選んで読んでいる間に時刻が来ても重ねて探さず、読み終えたら解ける（R8）', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([match(41, '2026-03-22T01:06:00Z'), match(42, '2026-03-22T01:07:00Z')])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(DEADLINE_MS - 1000)
      const slow = deferred<unknown>()
      api.getIncidentLlmText.mockReturnValueOnce(slow.promise)
      fireEvent.click(screen.getAllByRole('button', CHOICE)[0])
      const calls = searches()
      await advance(2000)
      expect(searches()).toBe(calls)
      expect(screen.getByRole('button', { name: '探しています…' })).toBeDisabled()
      await act(async () => slow.resolve({ ...GENERATED, id: 41 }))
      await advance(0)
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
      expect(storedText()).toBe('')
      await advance(DEADLINE_MS)
      expect(searches()).toBe(calls)
    })

    it('候補を読めなかった後に時刻が来ていたら、そのあと 1 回だけ探す', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([match(41, '2026-03-22T01:06:00Z'), match(42, '2026-03-22T01:07:00Z')])
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(DEADLINE_MS - 1000)
      let fail!: (error: unknown) => void
      api.getIncidentLlmText.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject }))
      fireEvent.click(screen.getAllByRole('button', CHOICE)[0])
      const calls = searches()
      await advance(2000)
      await act(async () => fail(new ApiError('x', 500, null)))
      await advance(0)
      expect(searches()).toBe(calls + 1)
    })

    it('時刻が来たときに探している探索が 1 件を見つけたら、読むのは 1 回で、その後に探さない', async () => {
      await renderWithPreview()
      const slow = deferred<unknown[]>()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockReturnValueOnce(slow.promise)
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(DEADLINE_MS + 1000)
      const calls = searches()
      await act(async () => slow.resolve([match(71, '2026-03-22T01:06:00Z')]))
      await advance(0)
      expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
      expect(api.getIncidentLlmText).toHaveBeenCalledTimes(1)
      expect(searches()).toBe(calls)
    })

    it('見つけた 1 件の本文を読めなかったときは、一覧ではなく文を読めなかった旨を出す', async () => {
      await renderWithPreview()
      api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockResolvedValueOnce([match(81, '2026-03-22T01:06:00Z')])
      api.getIncidentLlmText.mockRejectedValueOnce(new ApiError('サーバーの失敗', 500, null))
      api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
      fireEvent.click(screen.getByRole('button', SEND))
      await advance(0)
      expect(box()).toHaveTextContent('条件の合う文が 1 件見つかりましたが、読めませんでした。')
      expect(box()).not.toHaveTextContent('一覧を読めませんでした')
      expect(againEnabled()).toBe(false)
    })

    it('時刻の後に空で送り直す準備ができた後でも、探し直して 1 件の本文を読めなければ送り直す準備はさせない', async () => {
      await renderWithPreview()
      await sendAndLose()
      await advance(DEADLINE_MS)
      expect(againEnabled()).toBe(true)
      api.listIncidentLlmTexts.mockResolvedValueOnce([match(91, '2026-03-22T01:06:00Z')])
      api.getIncidentLlmText.mockRejectedValueOnce(new ApiError('サーバーの失敗', 500, null))
      fireEvent.click(screen.getByRole('button', { name: '保存されたかを確かめる' }))
      await advance(0)
      expect(box()).toHaveTextContent('条件の合う文が 1 件見つかりましたが、読めませんでした。')
      expect(againEnabled()).toBe(false)
    })
  })
})
