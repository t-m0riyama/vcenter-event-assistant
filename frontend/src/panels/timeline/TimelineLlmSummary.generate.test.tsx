import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NetworkError } from '../../api'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { GENERATED, ORIGINAL_HOST, PREVIEW, VCENTER_ID } from '../../test/incidentLlmFixtures'
import { TimelineLlmSummary } from './TimelineLlmSummary'

const api = vi.hoisted(() => ({
  listIncidents: vi.fn(), previewIncidentLlmText: vi.fn(), generateIncidentLlmText: vi.fn(),
  listIncidentLlmTexts: vi.fn(), getIncidentLlmText: vi.fn(), timeoutSignal: vi.fn(),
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
vi.mock('../../utils/abortSignals', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../utils/abortSignals')>()
  return { ...actual, timeoutSignal: (ms: number) => { api.timeoutSignal(ms); return actual.timeoutSignal(ms) } }
})

const SEND = { name: 'LLM に送る' }
const SUMMARY = { ...GENERATED, body: undefined, evidence: undefined }
const ME = { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' }
const fresh = (minutes = 15) => ({
  ...PREVIEW, server_time: new Date().toISOString(), expires_at: new Date(Date.now() + minutes * 60_000).toISOString(),
})

async function renderWithPreview(preview = fresh()) {
  api.previewIncidentLlmText.mockResolvedValue(preview)
  render(
    <AuthContext.Provider value={{ me: ME, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      <TimelineLlmSummary vcenters={[{ id: VCENTER_ID, name: 'vc-main' }]} timeoutSeconds={120} />
    </AuthContext.Provider>,
  )
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
  fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
  await screen.findByRole('region', { name: '送る内容の確認' })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('TimelineLlmSummary の送る操作', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.listIncidentLlmTexts.mockResolvedValue([])
    api.generateIncidentLlmText.mockResolvedValue(GENERATED)
  })

  it('送る操作は確認の欄のすぐ後にあり、送った後は結果を出してプレビューを消す', async () => {
    await renderWithPreview()
    expect(screen.queryByText(/まだ生成できません/)).toBeNull()
    const button = screen.getByRole('button', SEND)
    expect(screen.getByRole('region', { name: '送る内容の確認' }).compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText(/対応表は送りません。送った後は取り消せません/)).toBeInTheDocument()
    fireEvent.click(button)
    expect(await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })).toHaveTextContent(ORIGINAL_HOST)
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    expect(screen.queryByRole('button', SEND)).toBeNull()
    expect(screen.getByText(/LLM の出力のうち 2 件は/)).toBeInTheDocument()
    // 保存した文の一覧（インシデントの詳細）へのリンクを、結果の下に出す。
    expect(screen.getByRole('link', { name: 'インシデントの詳細で「保存した要約」を見る' })).toHaveAttribute('href', `#/incidents/${INCIDENT_ID}`)
    expect(api.generateIncidentLlmText).toHaveBeenCalledExactlyOnceWith(
      INCIDENT_ID, { preview_id: PREVIEW.preview_id, input_sha256: PREVIEW.input_sha256 }, expect.any(AbortSignal),
    )
    // 画面の時間切れは、設定の時間切れに 60 秒を足したもの。送る前の一覧を読む要求は 30 秒。
    expect(api.timeoutSignal.mock.calls).toEqual([[30_000], [180_000]])
  })

  it('送っている間は二度押しで送らず、選択と確かめる操作を止め、取り消せないことを出す', async () => {
    await renderWithPreview()
    const pending = deferred<typeof GENERATED>()
    api.generateIncidentLlmText.mockReturnValueOnce(pending.promise)
    fireEvent.click(screen.getByRole('button', SEND))
    const sending = await screen.findByRole('button', { name: '送っています…' })
    fireEvent.click(sending)
    expect(sending).toBeDisabled()
    expect(api.generateIncidentLlmText).toHaveBeenCalledTimes(1)
    for (const name of ['インシデント', '種類']) expect(screen.getByRole('combobox', { name })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '紐付いた対象に絞る' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '送る内容を確かめる' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'インシデントの一覧を読み直す' })).toBeDisabled()
    expect(screen.getByText(/最大 180 秒ほど.*サーバーでは生成が続き/)).toBeInTheDocument()
    await act(async () => pending.resolve(GENERATED))
    expect(screen.getByRole('combobox', { name: 'インシデント' })).toBeEnabled()
  })

  it('描画が追いつく前に 2 回押しても 1 回しか送らない', async () => {
    await renderWithPreview()
    api.generateIncidentLlmText.mockReturnValueOnce(deferred<typeof GENERATED>().promise)
    const send = screen.getByRole('button', SEND)
    await act(async () => {
      send.click()
      send.click()
    })
    expect(api.generateIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(api.listIncidentLlmTexts).toHaveBeenCalledTimes(1)
  })

  it('見積もりが上限を超えたプレビューは送れず、理由を出す', async () => {
    await renderWithPreview({ ...fresh(), estimated_input_tokens: 9000, max_input_tokens: 8000 })
    expect(screen.getByRole('button', SEND)).toBeDisabled()
    expect(screen.getByText(/上限を超えているため、送れません/)).toBeInTheDocument()
  })

  it('プレビューを使えなくなった失敗（409・5xx）では、プレビューを消して作り直しへ導く', async () => {
    await renderWithPreview()
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 409, 'preview_expired'))
    fireEvent.click(screen.getByRole('button', SEND))
    expect(await screen.findByRole('alert')).toHaveTextContent('「送る内容を確かめる」で作り直してください')
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    expect(screen.queryByRole('button', SEND)).toBeNull()
  })

  it('プレビューを使っていない失敗（429）では、プレビューを残して送り直せる', async () => {
    await renderWithPreview()
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 429, null, 15))
    fireEvent.click(screen.getByRole('button', SEND))
    expect(await screen.findByRole('alert')).toHaveTextContent('チャットと同じ回数の枠')
    expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
    expect(screen.getByRole('button', SEND)).toBeEnabled()
  })

  it('応答が届かなければ再送させず、送る前に無かった文を一覧から探して出す', async () => {
    await renderWithPreview()
    api.listIncidentLlmTexts
      .mockResolvedValueOnce([{ ...SUMMARY, id: 3 }])
      .mockResolvedValueOnce([
        { ...SUMMARY, id: 3 },
        { ...SUMMARY, id: 9, generated_by: 'bob' },
        { ...SUMMARY, id: 8, kind: 'report_draft' },
        { ...SUMMARY, id: 7 },
      ])
    api.generateIncidentLlmText.mockRejectedValueOnce(new NetworkError(new TypeError('Failed to fetch'), true))
    api.getIncidentLlmText.mockResolvedValue(GENERATED)
    fireEvent.click(screen.getByRole('button', SEND))
    expect(await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
    expect(api.getIncidentLlmText).toHaveBeenCalledExactlyOnceWith(INCIDENT_ID, 7, expect.any(AbortSignal))
    expect(screen.getByText(/応答は届きませんでしたが、保存した文が見つかりました/)).toBeInTheDocument()
    expect(screen.queryByRole('button', SEND)).toBeNull()
  })

  it('探しても見つからなければそう出し、もう一度探せる', async () => {
    await renderWithPreview()
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 504, null))
    fireEvent.click(screen.getByRole('button', SEND))
    expect(await screen.findByText(/生成できたかは分かりません/)).toBeInTheDocument()
    expect(await screen.findByText(/まだ見つかりません/)).toBeInTheDocument()
    expect(screen.queryByRole('button', SEND)).toBeNull()
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    api.listIncidentLlmTexts.mockResolvedValueOnce([SUMMARY])
    api.getIncidentLlmText.mockResolvedValue(GENERATED)
    fireEvent.click(screen.getByRole('button', { name: '保存されたかを確かめる' }))
    expect(await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
  })

  it('送る前に保存した文の一覧を読めなければ送らない', async () => {
    await renderWithPreview()
    api.listIncidentLlmTexts.mockRejectedValueOnce(new ApiError('x', 500, null))
    fireEvent.click(screen.getByRole('button', SEND))
    expect(await screen.findByRole('alert')).toHaveTextContent('送りませんでした')
    expect(api.generateIncidentLlmText).not.toHaveBeenCalled()
    expect(screen.getByRole('button', SEND)).toBeEnabled()
  })

  it('残り時間を出し、期限が切れたらプレビューを消して作り直しを促す', async () => {
    await renderWithPreview(fresh(14.5))
    expect(screen.getByText(/プレビューの残りは約 15 分/)).toBeInTheDocument()
    vi.clearAllMocks()
    api.previewIncidentLlmText.mockResolvedValue({ ...fresh(), expires_at: new Date(Date.now() + 200).toISOString() })
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('プレビューの期限が切れました'), { timeout: 3000 })
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
  })
})

describe('インシデントの詳細から開く（Issue #555 の PR F2b）', () => {
  const OLD = {
    id: '77777777-7777-4777-8777-777777777777', title: '50 件より古い件名', status: 'resolved' as const,
    started_at: '2025-01-01T00:00:00Z', created_at: '2025-01-01T00:00:00Z',
  }
  const taken = vi.fn()
  const tree = (props: Partial<Parameters<typeof TimelineLlmSummary>[0]> = {}) => (
    <AuthContext.Provider value={{ me: ME, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      <TimelineLlmSummary vcenters={[]} timeoutSeconds={120} onIncidentSelected={taken} {...props} />
    </AuthContext.Provider>
  )
  const select = () => screen.getByRole('combobox', { name: 'インシデント' })
  beforeEach(() => {
    vi.clearAllMocks()
    HTMLElement.prototype.scrollIntoView = vi.fn()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.listIncidentLlmTexts.mockResolvedValue([])
    api.previewIncidentLlmText.mockImplementation(() => Promise.resolve(fresh()))
  })

  it('一覧の 50 件に無いインシデントも選んだ状態になり、見出しへ移る。一覧を読み直しても外れず、そのまま送る内容を作れる', async () => {
    const view = render(tree({ incidentToSelect: OLD }))
    await waitFor(() => expect(select()).toHaveValue(OLD.id))
    expect(screen.getByRole('heading', { name: 'LLM で要約' })).toHaveFocus()
    expect(taken).toHaveBeenCalled()
    view.rerender(tree({ incidentToSelect: null }))
    await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
    fireEvent.click(screen.getByRole('button', { name: 'インシデントの一覧を読み直す' }))
    await waitFor(() => expect(api.listIncidents).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(select()).toHaveValue(OLD.id)
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    expect(await screen.findByRole('region', { name: '送る内容の確認' })).toHaveTextContent('50 件より古い件名（開始 ')
    expect(api.previewIncidentLlmText).toHaveBeenCalledWith(OLD.id, expect.anything(), expect.any(AbortSignal))
  })

  it('一覧にあるインシデントを渡されたら、選択肢を重ねない', async () => {
    render(tree({ incidentToSelect: INCIDENT_LIST.items[0] }))
    await waitFor(() => expect(api.listIncidents).toHaveBeenCalled())
    await act(async () => {})
    expect(select()).toHaveValue(INCIDENT_ID)
    expect(within(select()).getAllByRole('option', { name: new RegExp(INCIDENT_TITLE) })).toHaveLength(1)
  })

  it('消えていた（404）と言われたら、渡されたインシデントも選択肢から外す', async () => {
    api.previewIncidentLlmText.mockRejectedValue(new ApiError('x', 404, null, null, 'Incident not found'))
    const view = render(tree({ incidentToSelect: OLD }))
    view.rerender(tree())
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    await waitFor(() => expect(select()).toHaveValue(''))
    expect(screen.queryByRole('option', { name: /50 件より古い件名/ })).toBeNull()
  })

  it('送っている間は選択を替えず、替えなかったことを出す', async () => {
    const pending = deferred<typeof GENERATED>()
    api.generateIncidentLlmText.mockReturnValueOnce(pending.promise)
    const view = render(tree({ incidentToSelect: INCIDENT_LIST.items[0] }))
    view.rerender(tree())
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    fireEvent.click(await screen.findByRole('button', SEND))
    await screen.findByRole('button', { name: '送っています…' })
    view.rerender(tree({ incidentToSelect: OLD }))
    expect(await screen.findByRole('alert')).toHaveTextContent('「50 件より古い件名」に切り替えていません')
    expect(select()).toHaveValue(INCIDENT_ID)
    await act(async () => pending.resolve(GENERATED))
    expect(screen.getByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
  })

  it('一覧を読めなくても、渡されたインシデントが選ばれていることを見せる', async () => {
    api.listIncidents.mockRejectedValue(new Error('incidents offline'))
    render(tree({ incidentToSelect: OLD }))
    expect(await screen.findByRole('alert')).toHaveTextContent('incidents offline')
    expect(select()).toHaveValue(OLD.id)
    expect(within(select()).getByRole('option', { name: /50 件より古い件名/ })).toBeInTheDocument()
    expect(select()).toBeEnabled()
    expect(select()).toHaveAttribute('aria-busy', 'false')
    expect(within(select()).queryByRole('option', { name: '読み込み中…' })).toBeNull()
  })

  /** 渡されたインシデントのプレビューを作り、送る。 */
  const sendGiven = async (incident: typeof OLD | (typeof INCIDENT_LIST.items)[number]) => {
    const view = render(tree({ incidentToSelect: incident }))
    view.rerender(tree())
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    fireEvent.click(await screen.findByRole('button', SEND))
    return view
  }

  it('保存した文を探している間も、選択を替えない', async () => {
    api.listIncidentLlmTexts.mockResolvedValueOnce([]).mockReturnValueOnce(deferred<never[]>().promise)
    api.generateIncidentLlmText.mockRejectedValueOnce(new NetworkError(new TypeError('x'), true))
    const view = await sendGiven(INCIDENT_LIST.items[0])
    await screen.findByRole('button', { name: '探しています…' })
    view.rerender(tree({ incidentToSelect: OLD }))
    expect(await screen.findByText(/「50 件より古い件名」に切り替えていません/)).toBeInTheDocument()
    expect(select()).toHaveValue(INCIDENT_ID)
  })

  it('生成の間に消えていたら（incident_gone）、渡されたインシデントも選択肢から外す', async () => {
    api.generateIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 404, 'incident_gone'))
    await sendGiven(OLD)
    await waitFor(() => expect(select()).toHaveValue(''))
    expect(screen.queryByRole('option', { name: /50 件より古い件名/ })).toBeNull()
  })

  it('同じインシデントを渡し直しても、見ているプレビューを捨てない', async () => {
    const view = render(tree({ incidentToSelect: INCIDENT_LIST.items[0] }))
    view.rerender(tree())
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    await screen.findByRole('region', { name: '送る内容の確認' })
    view.rerender(tree({ incidentToSelect: { ...INCIDENT_LIST.items[0] } }))
    expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
  })
})
