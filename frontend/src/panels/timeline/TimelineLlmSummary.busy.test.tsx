import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NetworkError } from '../../api'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { PREVIEW, VCENTER_ID } from '../../test/incidentLlmFixtures'
import { TimelineLlmSummary } from './TimelineLlmSummary'

const api = vi.hoisted(() => ({
  listIncidents: vi.fn(), previewIncidentLlmText: vi.fn(), generateIncidentLlmText: vi.fn(), listIncidentLlmTexts: vi.fn(),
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
}))

const CONFIRM = { name: '送る内容を確かめる' }
const BUSY = new ApiError('混み合っています', 503, 'aggregation_busy', 5)
const fresh = () => ({
  ...PREVIEW, server_time: new Date().toISOString(), expires_at: new Date(Date.now() + 15 * 60_000).toISOString(),
})

function view(timelineLoading: boolean) {
  return (
    <AuthContext.Provider value={{ me: AUTH_DISABLED_ME, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      <TimelineLlmSummary vcenters={[{ id: VCENTER_ID, name: 'vc-main' }]} timeoutSeconds={120} timelineLoading={timelineLoading} />
    </AuthContext.Provider>
  )
}

/** インシデントを選んだところまで進め、以降の待ちは偽の時計で進める。 */
async function renderSelected(timelineLoading = false) {
  const utils = render(view(timelineLoading))
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
  vi.useFakeTimers()
  return utils
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

describe('TimelineLlmSummary の混み合い（503）への対策', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.listIncidentLlmTexts.mockResolvedValue([])
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('集計の枠の取り合い（503）なら、やり直し中と出して 1.5 秒後に 1 回だけ作り直す', async () => {
    await renderSelected()
    api.previewIncidentLlmText.mockRejectedValueOnce(BUSY).mockResolvedValueOnce(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    expect(screen.getByRole('button', { name: 'やり直しています…' })).toBeDisabled()
    expect(screen.getByText(/混み合っていたため、少し待ってからもう一度作ります/)).toBeInTheDocument()
    await advance(1499)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    await advance(1)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('やり直しても混み合っていれば、それ以上はやり直さずに理由を出す', async () => {
    await renderSelected()
    api.previewIncidentLlmText.mockRejectedValue(BUSY)
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('alert')).toHaveTextContent('集計の処理が混み合っています')
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
  })

  it.each([
    ['LLM が未設定の 503', new ApiError('LLM が未設定です。', 503, 'llm_not_configured', null, 'LLM が未設定です。')],
    ['符号の無い 503', new ApiError('使えません', 503, null, null)],
    ['レート制限（429）', new ApiError('多すぎます', 429, null, 15)],
  ])('%s ではやり直さない', async (_label, error) => {
    await renderSelected()
    api.previewIncidentLlmText.mockRejectedValue(error)
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('やり直しを待つ間に選び直したら、古い選択ではやり直さない', async () => {
    await renderSelected()
    api.previewIncidentLlmText.mockRejectedValueOnce(BUSY)
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
  })

  it('作っている間に選び直してから混み合いの 503 が返っても、古い選択ではやり直さない', async () => {
    await renderSelected()
    let fail!: (error: unknown) => void
    api.previewIncidentLlmText.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject }))
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await act(async () => fail(BUSY))
    expect(screen.queryByRole('button', { name: 'やり直しています…' })).toBeNull()
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', CONFIRM)).toBeEnabled()
  })

  it('やり直しの直前にタイムラインを読み込んでいれば、読み込みが終わるまで待ってから作り直す', async () => {
    const { rerender } = await renderSelected()
    api.previewIncidentLlmText.mockRejectedValueOnce(BUSY).mockResolvedValueOnce(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    rerender(view(true))
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'やり直しています…' })).toBeDisabled()
    rerender(view(false))
    await advance(0)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
  })

  it('タイムラインの読み込みが終わるのを待つ間に選び直したら、古い選択ではやり直さない', async () => {
    const { rerender } = await renderSelected()
    api.previewIncidentLlmText.mockRejectedValueOnce(BUSY)
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    rerender(view(true))
    await advance(2_000)
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    rerender(view(false))
    await advance(10_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
  })

  it('作っている間に範囲を切り替えて待ちに入った作り直しは、前のプレビューが片付いた時点でタイムラインを読み込んでいれば、終わってから 1 回だけ送る', async () => {
    const { rerender } = await renderSelected()
    let finish!: (value: unknown) => void
    api.previewIncidentLlmText.mockReturnValueOnce(new Promise((resolve) => { finish = resolve })).mockResolvedValue(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    fireEvent.click(screen.getByRole('radio', { name: '紐付いた対象に絞る' }))
    await advance(600)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    rerender(view(true))
    await act(async () => finish(fresh()))
    await advance(5_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    rerender(view(false))
    await advance(0)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    )
    await advance(5_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('region', { name: '送る内容の確認' })).toBeInTheDocument()
  })

  it('やり直しを待つ間に範囲を切り替えたら、待ちを止めて新しい範囲ですぐ作る', async () => {
    await renderSelected()
    api.previewIncidentLlmText.mockRejectedValueOnce(BUSY).mockResolvedValueOnce(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    fireEvent.click(screen.getByRole('radio', { name: '紐付いた対象に絞る' }))
    await advance(600)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    )
  })

  it('LLM に送る要求は、混み合いの 503 でも自動ではやり直さない', async () => {
    await renderSelected()
    api.previewIncidentLlmText.mockResolvedValueOnce(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    api.generateIncidentLlmText.mockRejectedValue(BUSY)
    fireEvent.click(screen.getByRole('button', { name: 'LLM に送る' }))
    await advance(10_000)
    expect(api.generateIncidentLlmText).toHaveBeenCalledTimes(1)
  })

  it('タイムラインの読み込み中は確かめる操作を止めて理由を出し、終わったら押せるように戻す', async () => {
    const { rerender } = await renderSelected(true)
    const button = screen.getByRole('button', CONFIRM)
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription(/タイムラインを読み込んでいる間は作れません/)
    rerender(view(false))
    expect(button).toBeEnabled()
    expect(button).not.toHaveAccessibleDescription(/タイムラインを読み込んでいる間/)
  })

  it('範囲の切り替えによる作り直しは、タイムラインの読み込みが終わるまで待ってから送る', async () => {
    const { rerender } = await renderSelected()
    api.previewIncidentLlmText.mockResolvedValue(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    rerender(view(true))
    fireEvent.click(screen.getByRole('radio', { name: '紐付いた対象に絞る' }))
    await advance(5_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    rerender(view(false))
    await advance(0)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    )
  })

  it('応答が届かなかったインシデントでは、タイムラインの読み込みが終わっても作らず、案内は不確かな旨を出す', async () => {
    const { rerender } = await renderSelected()
    api.previewIncidentLlmText.mockResolvedValue(fresh())
    fireEvent.click(screen.getByRole('button', CONFIRM))
    await advance(0)
    api.generateIncidentLlmText.mockRejectedValue(new NetworkError(new TypeError('Failed to fetch'), true))
    fireEvent.click(screen.getByRole('button', { name: 'LLM に送る' }))
    await advance(0)
    rerender(view(true))
    const button = screen.getByRole('button', CONFIRM)
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription(/前の生成が保存されたかが分かるまで/)
    rerender(view(false))
    await advance(5_000)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(button).toBeDisabled()
  })
})
