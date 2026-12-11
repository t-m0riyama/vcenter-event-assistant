import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NetworkError } from '../../api'
import type { Me } from '../../api/schemas'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { GENERATED, PREVIEW, VCENTER_ID } from '../../test/incidentLlmFixtures'
import { TimelineLlmSummary } from './TimelineLlmSummary'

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
const RESULT = { name: 'LLM の文（調査の要約）' }
const ALICE: Me = { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' }
const SUMMARY = { ...GENERATED, body: undefined, evidence: undefined, dropped_sentences: undefined }
const OTHER_ID = '99999999-9999-4999-8999-999999999999'
const LIST = {
  ...INCIDENT_LIST, total: 2,
  items: [...INCIDENT_LIST.items, { ...INCIDENT_LIST.items[0], id: OTHER_ID, title: '別のインシデント' }],
}
const LOST = () => new NetworkError(new TypeError('Failed to fetch'), true)
/** 設定の時間切れ 120 秒に余裕の 60 秒を足した、サーバーの生成が終わるはずの時刻（送ってから）。 */
const DEADLINE_MS = 180_000

/** サーバーの時刻を今の端末の時刻とし、期限はその 15 分後のプレビュー。 */
const fresh = (skewMs = 0) => {
  const server = Date.now() + skewMs
  return { ...PREVIEW, server_time: new Date(server).toISOString(), expires_at: new Date(server + 15 * 60_000).toISOString() }
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

/** インシデントを選んだところで偽の時計に切り替え、プレビューを作る。 */
async function renderWithPreview(me: Me = ALICE, preview?: () => typeof PREVIEW) {
  render(
    <AuthContext.Provider value={{ me, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      <TimelineLlmSummary vcenters={[{ id: VCENTER_ID, name: 'vc-main' }]} timeoutSeconds={120} />
    </AuthContext.Provider>,
  )
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
  vi.useFakeTimers()
  api.previewIncidentLlmText.mockImplementation(async () => (preview ?? fresh)())
  fireEvent.click(screen.getByRole('button', CONFIRM))
  await advance(0)
  expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
}

/** 送って、応答が届かなかったところまで進める（送る前の一覧は `before`）。 */
async function sendAndLose(before: unknown[] = [], after: unknown[] = []) {
  api.listIncidentLlmTexts.mockResolvedValueOnce(before).mockResolvedValueOnce(after)
  api.generateIncidentLlmText.mockRejectedValueOnce(LOST())
  fireEvent.click(screen.getByRole('button', SEND))
  await advance(0)
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('TimelineLlmSummary の応答が不確かなときと期限', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listIncidents.mockResolvedValue(LIST)
    api.listIncidentLlmTexts.mockResolvedValue([])
    api.generateIncidentLlmText.mockResolvedValue(GENERATED)
    api.getIncidentLlmText.mockImplementation(async (_incident: string, id: number) => ({ ...GENERATED, id }))
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('不確かな間は、作り直しも送る操作もできない。選び直しても戻れば箱は残る', async () => {
    await renderWithPreview()
    await sendAndLose()
    expect(screen.getByText(/生成できたかは分かりません/)).toBeInTheDocument()
    expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
    expect(screen.queryByRole('button', SEND)).toBeNull()
    // 範囲を替えても作り直さない。種類を替えても箱は消えない。
    fireEvent.click(screen.getByRole('radio', { name: '紐付いた対象に絞る' }))
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await advance(1000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/生成できたかは分かりません/)).toBeInTheDocument()
    // 別のインシデントでは作れる。戻ると箱が残っていて、作れない。
    fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: OTHER_ID } })
    expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
    fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
    expect(screen.getByText(/生成できたかは分かりません/)).toBeInTheDocument()
    expect(screen.getByRole('button', CONFIRM)).toBeDisabled()
    expect(api.generateIncidentLlmText).toHaveBeenCalledTimes(1)
  })

  it('生成が終わるはずの時刻を過ぎ、そのあと探して見つからなかったときだけ、送り直す準備ができる', async () => {
    await renderWithPreview()
    await sendAndLose()
    const box = screen.getByText(/生成できたかは分かりません/).closest('div') as HTMLElement
    expect(box).not.toHaveTextContent('同じプレビューでは送り直せません')
    expect(box).toHaveTextContent('送ってから最大 180 秒ほどで文が保存されることがあります')
    expect(box).toHaveTextContent('もう一度 LLM に送ることになり')
    expect(box).toHaveTextContent('LLM の費用と回数の枠')
    // 時刻の前に探して見つからなくても、まだ押せない。
    expect(screen.getByText(/まだ見つかりません/)).toBeInTheDocument()
    expect(screen.getByRole('button', AGAIN)).toBeDisabled()
    fireEvent.click(screen.getByRole('button', CHECK))
    await advance(0)
    expect(screen.getByRole('button', AGAIN)).toBeDisabled()
    // 時刻を過ぎると自動で 1 回探し、見つからなければ押せる。「最大 180 秒」の文は消す。
    const calls = api.listIncidentLlmTexts.mock.calls.length
    await advance(DEADLINE_MS)
    expect(api.listIncidentLlmTexts).toHaveBeenCalledTimes(calls + 1)
    expect(box).not.toHaveTextContent('最大 180 秒')
    expect(box).toHaveTextContent('生成が終わるはずの時刻を過ぎました')
    expect(screen.getByRole('button', AGAIN)).toBeEnabled()
    fireEvent.click(screen.getByRole('button', AGAIN))
    expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
    expect(screen.getByRole('button', CONFIRM)).toHaveFocus()
  })

  it('時刻を過ぎても、探して読めなかったときは送り直す準備をさせない', async () => {
    await renderWithPreview()
    await sendAndLose()
    api.listIncidentLlmTexts.mockRejectedValueOnce(new ApiError('x', 500, null))
    await advance(DEADLINE_MS)
    expect(screen.getByText(/保存した文の一覧を読めませんでした/)).toBeInTheDocument()
    expect(screen.getByRole('button', AGAIN)).toBeDisabled()
    // 一度は空と分かって押せるようになっても、探し直して読めなければ、また押せなくする。
    fireEvent.click(screen.getByRole('button', CHECK))
    await advance(0)
    expect(screen.getByRole('button', AGAIN)).toBeEnabled()
    api.listIncidentLlmTexts.mockRejectedValueOnce(new ApiError('x', 500, null))
    fireEvent.click(screen.getByRole('button', CHECK))
    await advance(0)
    expect(screen.getByRole('button', AGAIN)).toBeDisabled()
  })

  it('探すのは、送ったプレビューと指紋・種類・期間・生成した人が同じで、送る前に無かった文だけ', async () => {
    await renderWithPreview()
    await sendAndLose([{ ...SUMMARY, id: 3 }], [
      { ...SUMMARY, id: 3 },
      { ...SUMMARY, id: 9, input_sha256: 'b'.repeat(64) },
      { ...SUMMARY, id: 8, kind: 'report_draft' },
      { ...SUMMARY, id: 6, period_to: '2026-03-22T02:00:00Z' },
      { ...SUMMARY, id: 5, generated_by: 'bob' },
      { ...SUMMARY, id: 7 },
    ])
    await advance(0)
    expect(screen.getByRole('region', RESULT)).toBeInTheDocument()
    expect(api.getIncidentLlmText).toHaveBeenCalledExactlyOnceWith(INCIDENT_ID, 7, expect.any(AbortSignal))
    expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
    // 見つかれば不確かでなくなり、また作れる。
    expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
  })

  it.each([['認証あり', ALICE], ['認証なし', AUTH_DISABLED_ME]])(
    '条件の合う文が 2 件以上なら決めつけず、古い順に並べて選ばせる（%s）', async (_label, me) => {
      await renderWithPreview(me)
      await sendAndLose([], [
        { ...SUMMARY, id: 12, generated_at: '2026-03-22T01:07:00Z' },
        { ...SUMMARY, id: 11, generated_at: '2026-03-22T01:06:00Z' },
      ])
      expect(screen.getByText('条件の合う文が 2 件あります。どれが今回の文かは分かりません（古い順に出します）。')).toBeInTheDocument()
      expect(api.getIncidentLlmText).not.toHaveBeenCalled()
      expect(screen.queryByRole('region', RESULT)).toBeNull()
      const choices = screen.getAllByRole('button', { name: /^この文を開く/ })
      expect(choices.map((b) => b.textContent)).toEqual([
        expect.stringContaining(formatIsoInTimeZone('2026-03-22T01:06:00Z', 'UTC')),
        expect.stringContaining(formatIsoInTimeZone('2026-03-22T01:07:00Z', 'UTC')),
      ])
      fireEvent.click(choices[1])
      await advance(0)
      expect(api.getIncidentLlmText).toHaveBeenCalledExactlyOnceWith(INCIDENT_ID, 12, expect.any(AbortSignal))
      expect(screen.getByRole('region', RESULT)).toBeInTheDocument()
      expect(screen.queryByText(/生成できたかは分かりません/)).toBeNull()
    },
  )

  it.each([['20 分進んだ', -20], ['20 分遅れた', 20]])(
    '端末の時計が%s端末でも、期限はサーバーの時刻との差で数える', async (_label, skewMinutes) => {
      await renderWithPreview(ALICE, () => fresh(skewMinutes * 60_000))
      expect(screen.getByText(/プレビューの残りは約 15 分/)).toBeInTheDocument()
      await advance(14 * 60_000)
      expect(screen.getByRole('button', SEND)).toBeEnabled()
      await advance(60_000)
      expect(screen.getByRole('alert')).toHaveTextContent('プレビューの期限が切れました')
      expect(screen.queryByRole('button', SEND)).toBeNull()
    },
  )

  it('送っている間に期限が過ぎ、プレビューを残す失敗が返ったら、送り終えた時点でプレビューを捨てる', async () => {
    await renderWithPreview()
    const pending = deferred<typeof GENERATED>()
    api.generateIncidentLlmText.mockReturnValueOnce(pending.promise)
    fireEvent.click(screen.getByRole('button', SEND))
    await advance(15 * 60_000 + 1)
    expect(screen.getByRole('button', { name: '送っています…' })).toBeInTheDocument()
    await act(async () => pending.reject(new ApiError('x', 429, 'incident_llm_generate_busy')))
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('同時に 1 件まで')
    expect(alert).toHaveTextContent('プレビューの期限も切れました')
    expect(alert).toHaveFocus()
    expect(screen.queryByRole('button', SEND)).toBeNull()
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
  })

  it('送っている間に期限が過ぎても、成功すれば結果だけを出す（期限切れの文は出さない）', async () => {
    await renderWithPreview()
    const pending = deferred<typeof GENERATED>()
    api.generateIncidentLlmText.mockReturnValueOnce(pending.promise)
    fireEvent.click(screen.getByRole('button', SEND))
    await advance(15 * 60_000 + 1)
    await act(async () => pending.resolve(GENERATED))
    expect(screen.getByRole('region', RESULT)).toBeInTheDocument()
    expect(screen.queryByText(/期限が切れました/)).toBeNull()
  })

  it('送り終えたら結果の見出しへ、プレビューを捨てる失敗なら失敗の文へ、読み上げの位置を移す', async () => {
    await renderWithPreview()
    fireEvent.click(screen.getByRole('button', SEND))
    await advance(0)
    expect(screen.getByRole('heading', RESULT)).toHaveFocus()
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 409, 'preview_expired'))
    fireEvent.click(screen.getByRole('button', SEND))
    await advance(0)
    expect(screen.getByRole('alert')).toHaveFocus()
  })

  it('応答が届かなかったら、不確かな旨の箱へ読み上げの位置を移す', async () => {
    await renderWithPreview()
    await sendAndLose()
    expect(screen.getByText(/生成できたかは分かりません/).closest('div')).toHaveFocus()
  })

  it('もう一度「送る内容を確かめる」を押すと、作り直している間は古いプレビューと送る操作を出さない', async () => {
    await renderWithPreview()
    const pending = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(pending.promise)
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    expect(screen.queryByRole('button', SEND)).toBeNull()
    await act(async () => pending.resolve(fresh()))
    expect(screen.getByRole('button', SEND)).toBeEnabled()
  })

  it('保存の時点の上限（作り直しの符号）では、プレビューを捨てる', async () => {
    await renderWithPreview()
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 409, 'incident_llm_text_limit_after_generate'))
    fireEvent.click(screen.getByRole('button', SEND))
    await advance(0)
    expect(screen.getByRole('alert')).toHaveTextContent('保存していません')
    expect(screen.queryByRole('button', SEND)).toBeNull()
  })
})
