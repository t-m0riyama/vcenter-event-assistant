import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api'
import type { IncidentLlmPreviewRequest } from '../../api/schemas/incidentLlmTexts'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { DROPPED_VCENTER_ID, HOST_TOKEN, ORIGINAL_HOST, PREVIEW, VCENTER_ID } from '../../test/incidentLlmFixtures'
import { TimelineLlmSummary } from './TimelineLlmSummary'

const api = vi.hoisted(() => ({ listIncidents: vi.fn(), previewIncidentLlmText: vi.fn() }))

vi.mock('../../api/incidents', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidents')>(),
  listIncidents: api.listIncidents,
}))
vi.mock('../../api/incidentLlmTexts', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidentLlmTexts')>(),
  previewIncidentLlmText: api.previewIncidentLlmText,
}))

const VCENTERS = [{ id: VCENTER_ID, name: 'vc-main' }, { id: DROPPED_VCENTER_ID, name: 'vc-branch' }]
const REVIEW = { name: '送る内容の確認' }
/** 範囲の切り替えの後の待ち（500ms）を超えて待つ。 */
const AFTER_DELAY = { timeout: 3000 }

function withAuth(children: ReactNode, authEnabled: boolean) {
  const me = authEnabled ? { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' } : AUTH_DISABLED_ME
  return (
    <AuthContext.Provider value={{ me, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      {children}
    </AuthContext.Provider>
  )
}

async function renderReady(authEnabled = true) {
  const view = render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} />, authEnabled))
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
  return view
}

const pressPreview = () => fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
const scopeRadio = (scope: 'all' | 'linked') =>
  screen.getByRole('radio', { name: scope === 'all' ? '対象を絞らない' : '紐付いた対象に絞る' })

/** 応答を止めておける要求。 */
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

/** 要求の範囲をそのまま返すプレビュー。 */
const echoScope = (_id: string, body: IncidentLlmPreviewRequest) => Promise.resolve({ ...PREVIEW, target_scope: body.target_scope })

describe('TimelineLlmSummary', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.previewIncidentLlmText.mockResolvedValue(PREVIEW)
  })

  it('解決済みを含むインシデントから選び、既定は「対象を絞らない」でプレビューを作る', async () => {
    await renderReady()
    expect(api.listIncidents).toHaveBeenCalledWith(expect.objectContaining({ statuses: ['open', 'monitoring', 'resolved'] }))
    expect(scopeRadio('all')).toBeChecked()
    // ここでは送らないことを、ボタンの近くに書く。
    expect(screen.getByText('この操作では LLM に送りません。')).toBeInTheDocument()
    pressPreview()
    expect(screen.getByRole('status')).toHaveTextContent('送る内容を作っています。')
    await screen.findByRole('region', REVIEW)
    expect(screen.getByRole('status')).toHaveTextContent('送る内容を表示しました。')
    expect(api.previewIncidentLlmText).toHaveBeenCalledExactlyOnceWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'all' }, expect.any(AbortSignal),
    )
  })

  it('同じ件名のインシデントを開始の時刻と短い ID で見分け、選んだ方を確認の欄に出して、その ID で送る', async () => {
    const otherId = '99999999-9999-4999-8999-999999999999'
    const base = INCIDENT_LIST.items[0]
    api.listIncidents.mockResolvedValue({
      items: [base, { ...base, id: otherId, started_at: '2026-03-01T09:00:00Z' }],
      total: 2,
    })
    render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} timeZone="UTC" />, true))
    const other = await screen.findByRole('option', { name: /ID 99999999/ })
    expect(other).toHaveTextContent(`${INCIDENT_TITLE}（開始 `)
    expect(screen.getByRole('option', { name: /ID 11111111/ })).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: otherId } })
    pressPreview()
    const review = await screen.findByRole('region', REVIEW)
    expect(review).toHaveTextContent(`インシデント: ${INCIDENT_TITLE}（開始 `)
    expect(review).toHaveTextContent('ID 99999999）。件名は LLM に送りません。')
    expect(api.previewIncidentLlmText).toHaveBeenCalledWith(otherId, expect.anything(), expect.any(AbortSignal))
  })

  it('紐付けた記録だけでなく、紐付けていない対象も入る期間の手掛かりを送ることを書く', async () => {
    await renderReady()
    expect(screen.getByText(/その期間のタイムラインの手掛かりを匿名化して.*紐付けていない対象の出来事も入ります。/)).toBeInTheDocument()
  })

  it('送る内容と元の名前の対応を分けて出し、元の名前は送る内容の欄に出さない', async () => {
    await renderReady()
    pressPreview()
    const sent = within(await screen.findByRole('region', { name: 'LLM に送る内容' }))
    const map = within(screen.getByRole('region', { name: 'トークンと元の名前の対応（LLM には送りません）' }))
    expect(sent.getByText(HOST_TOKEN, { selector: 'mark' })).toBeInTheDocument()
    expect(sent.queryByText(new RegExp(ORIGINAL_HOST))).toBeNull()
    expect(sent.getByText(/このほかに、決まった指示の文を送ります。/)).toHaveTextContent(/\d+ 字・\d+ 行です/)
    expect(map.getByRole('cell', { name: ORIGINAL_HOST })).toBeInTheDocument()
    expect(map.getByRole('cell', { name: HOST_TOKEN })).toHaveClass('llm-preview__token')
    // 見積もりのトークン数は出すが、金額は出さない。種別をそのまま送ることを送る内容の近くに書く。
    const review = screen.getByRole('region', REVIEW)
    expect(review).toHaveTextContent('見積もりの入力トークン数: 1,234（上限 8,000）')
    expect(review.textContent).not.toMatch(/円|\$|USD|料金/)
    expect(review).toHaveTextContent('イベントの種別は置き換えずにそのまま送ります')
    expect(review).toHaveTextContent('1 回だけ')
  })

  it('期間の切り詰め・区画を作らなかった対象・省いた区画・写しだけを出す（紐付いた対象に絞るとき）', async () => {
    api.previewIncidentLlmText.mockResolvedValue({
      ...PREVIEW,
      target_scope: 'linked',
      period_clipped_from: '2025-12-01T00:00:00Z',
      vcenters_dropped: [DROPPED_VCENTER_ID],
      targets_dropped: [{ vcenter_id: VCENTER_ID, entity_moid: 'host-9', entity_name: 'esx-dropped' }],
      unidentified_copies: 2,
      omitted_sections: [{ vcenter_id: VCENTER_ID, entity_moid: null }],
      unreadable_saved_results: 1,
      excluded_alert_evidence_results: 3,
      copies_only: true,
      estimated_input_tokens: 9000,
      token_trimmed: { timelines: 1, saved_results: 2 },
    })
    await renderReady()
    pressPreview()
    const review = await screen.findByRole('region', REVIEW)
    for (const text of [
      '90 日を超えるため', '区画を作らなかった対象: esx-dropped', '対象を特定できない写し 2 件', 'からは、タイムラインの区画を作りません（写しは送ります）',
      '行数が多すぎて省いた区画: 1', '区画 1 件と保存した結果 2 件を外しました', '読めなかった保存の結果 1 件',
      '自動のスナップショットの結果 3 件は送りません', '写しと保存した結果だけで作りました',
      '上限を超えています。すでに紐付いた対象に絞っています。',
    ]) expect(review).toHaveTextContent(text)
    expect(review).not.toHaveTextContent('で減らせます')
    // 絞るときは vCenter で選ばないので、vCenter の注記は出さない（サーバーも空で返す）。
    expect(review).not.toHaveTextContent('区画を作らなかった vCenter')
  })

  it('対象を絞らないときは区画を作らなかった vCenter を出し、対象の注記は出さない（vCenter ごとの区画で送るため）', async () => {
    api.previewIncidentLlmText.mockResolvedValue({
      ...PREVIEW,
      vcenters_dropped: [DROPPED_VCENTER_ID],
      targets_dropped: [{ vcenter_id: VCENTER_ID, entity_moid: 'host-9', entity_name: 'esx-dropped' }],
    })
    await renderReady()
    pressPreview()
    const review = await screen.findByRole('region', REVIEW)
    expect(review).toHaveTextContent('区画を作らなかった vCenter: vc-branch（写しの多い 3 台まで作ります。写しは送ります）')
    expect(review).not.toHaveTextContent('区画を作らなかった対象')
  })

  it('当てはまらない注記は出さない（対象を絞らないときの特定できない写し、0 件の読めなかった結果）', async () => {
    api.previewIncidentLlmText.mockResolvedValue({ ...PREVIEW, unidentified_copies: 3, estimated_input_tokens: 9000 })
    await renderReady()
    pressPreview()
    const review = await screen.findByRole('region', REVIEW)
    expect(review.querySelector('.llm-preview__notes')).toBeNull()
    for (const text of ['対象を特定できない写し', '読めなかった保存の結果', '自動のスナップショット', '写しと保存した結果だけ', '区画を作らなかった']) {
      expect(review).not.toHaveTextContent(text)
    }
    expect(review).toHaveTextContent('上限を超えています。「紐付いた対象に絞る」で減らせます。')
  })

  it('対象の範囲を切り替えると、古いプレビューを捨て、少し待ってから新しい範囲で作り直す', async () => {
    api.previewIncidentLlmText.mockImplementation(echoScope)
    await renderReady()
    pressPreview()
    await screen.findByRole('region', REVIEW)
    fireEvent.click(scopeRadio('linked'))
    expect(screen.queryByRole('region', REVIEW)).toBeNull()
    expect(screen.getByRole('button', { name: '作っています…' })).toBeDisabled()
    // すぐには送らない（間をおいて切り替え直すと、その分の要求を出さずに済む）。
    await new Promise((resolve) => setTimeout(resolve, 100))
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    ), AFTER_DELAY)
    expect(await screen.findByRole('region', REVIEW)).toHaveTextContent('対象の範囲: 紐付いた対象に絞る')
  })

  it('作っている間に 12 回すばやく切り替えても要求は 2 件までで、最後の選択のプレビューが出る', async () => {
    const first = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(first.promise).mockImplementation(echoScope)
    await renderReady()
    pressPreview()
    for (let i = 0; i < 12; i++) fireEvent.click(scopeRadio(i % 2 === 0 ? 'linked' : 'all'))
    fireEvent.click(scopeRadio('linked'))
    // 待ちが過ぎても、前の要求が終わるまでは新しい要求を出さない。
    await new Promise((resolve) => setTimeout(resolve, 700))
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    await act(async () => first.resolve(PREVIEW))
    expect(await screen.findByRole('region', REVIEW)).toHaveTextContent('対象の範囲: 紐付いた対象に絞る')
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    )
  })

  it('プレビューを見ている間に 12 回すばやく切り替えても、作り直しは最後の選択で 1 回だけ', async () => {
    api.previewIncidentLlmText.mockImplementation(echoScope)
    await renderReady()
    pressPreview()
    await screen.findByRole('region', REVIEW)
    for (let i = 0; i < 12; i++) fireEvent.click(scopeRadio(i % 2 === 0 ? 'linked' : 'all'))
    expect(await screen.findByRole('region', REVIEW, AFTER_DELAY)).toHaveTextContent('対象の範囲: 対象を絞らない')
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(2)
  })

  it('断られた後に範囲を切り替えると作り直す。プレビューを作る前の切り替えでは作らない', async () => {
    await renderReady()
    fireEvent.click(scopeRadio('linked'))
    await new Promise((resolve) => setTimeout(resolve, 700))
    expect(api.previewIncidentLlmText).not.toHaveBeenCalled()
    api.previewIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 409, 'incident_llm_no_targets'))
    pressPreview()
    expect(await screen.findByRole('alert')).toHaveTextContent('紐付いた対象がありません')
    fireEvent.click(scopeRadio('all'))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(await screen.findByRole('region', REVIEW, AFTER_DELAY)).toBeInTheDocument()
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'all' }, expect.any(AbortSignal),
    )
  })

  it('インシデントや種類を変えたら、前のプレビューを捨てて遅れた応答も出さない', async () => {
    await renderReady()
    const late = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(late.promise)
    pressPreview()
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await act(async () => late.resolve(PREVIEW))
    expect(screen.queryByRole('region', REVIEW)).toBeNull()
  })

  it.each([
    ['取り消し', new DOMException('aborted', 'AbortError')],
    ['503', new ApiError('混み合っています', 503, null)],
  ])('選び直した後に遅れて届いた失敗（%s）は、新しい選択の画面に出さない', async (_name, failure) => {
    await renderReady()
    const late = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(late.promise)
    pressPreview()
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await act(async () => late.reject(failure))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('button', { name: '送る内容を確かめる' })).toBeEnabled()
  })

  it('前の要求が終わる前に押し直したら、終わってから 1 回だけ送る', async () => {
    await renderReady()
    const late = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(late.promise)
    pressPreview()
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    pressPreview()
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    await act(async () => late.resolve(PREVIEW))
    await screen.findByRole('region', REVIEW)
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'report_draft', target_scope: 'all' }, expect.any(AbortSignal),
    )
  })

  it('作っている間はボタンを止め、二度押しても 1 回だけ送る', async () => {
    await renderReady()
    const pending = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(pending.promise)
    const button = screen.getByRole('button', { name: '送る内容を確かめる' })
    fireEvent.click(button)
    fireEvent.click(button)
    expect(api.previewIncidentLlmText).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '作っています…' })).toBeDisabled()
    await act(async () => pending.resolve(PREVIEW))
  })

  it('断られたら符号ごとの文を出し、プレビューは出さない', async () => {
    api.previewIncidentLlmText.mockRejectedValue(new ApiError('x', 409, 'incident_llm_no_targets'))
    await renderReady()
    pressPreview()
    expect(await screen.findByRole('alert')).toHaveTextContent('紐付いた対象がありません')
    expect(screen.queryByRole('region', REVIEW)).toBeNull()
  })

  it('認証が無効なら、同じインシデントでは後のプレビューが前を無効にすることを書く', async () => {
    await renderReady(false)
    pressPreview()
    expect(await screen.findByRole('region', REVIEW))
      .toHaveTextContent('同じインシデントでは、後に作ったプレビューが前のプレビューを無効にします')
  })

  it('認証が有効なら、前のプレビューを無効にする注記は出さない', async () => {
    await renderReady(true)
    pressPreview()
    expect(await screen.findByRole('region', REVIEW)).not.toHaveTextContent('前のプレビューを無効にします')
  })

  it('インシデントの一覧を読めなければ理由を出し、読み直せる', async () => {
    api.listIncidents.mockRejectedValueOnce(new ApiError('一覧を読めませんでした。', 500, null))
    render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} />, true))
    expect(await screen.findByRole('alert')).toHaveTextContent('一覧を読めませんでした。')
    fireEvent.click(screen.getByRole('button', { name: 'インシデントの一覧を読み直す' }))
    expect(await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })).toBeInTheDocument()
  })

  it('タブが表に出たとき・知らせを受けたとき・ボタンで一覧を読み直し、新しいインシデントを選べる', async () => {
    const view = render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} active />, true))
    await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
    expect(api.listIncidents).toHaveBeenCalledTimes(1)
    view.rerender(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} active={false} />, true))
    expect(api.listIncidents).toHaveBeenCalledTimes(1)
    const created = { ...INCIDENT_LIST.items[0], id: '88888888-8888-4888-8888-888888888888', title: '作ったばかり' }
    api.listIncidents.mockResolvedValue({ items: [created, ...INCIDENT_LIST.items], total: 2 })
    view.rerender(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} active />, true))
    expect(await screen.findByRole('option', { name: /作ったばかり/ })).toBeInTheDocument()
    expect(api.listIncidents).toHaveBeenCalledTimes(2)
    view.rerender(withAuth(<TimelineLlmSummary vcenters={VCENTERS} timeoutSeconds={120} active incidentsRevision={1} />, true))
    await waitFor(() => expect(api.listIncidents).toHaveBeenCalledTimes(3))
    fireEvent.click(screen.getByRole('button', { name: 'インシデントの一覧を読み直す' }))
    await waitFor(() => expect(api.listIncidents).toHaveBeenCalledTimes(4))
  })

  it('インシデントが見つからない（404）と言われたら一覧を読み直し、消えたインシデントの選択を外す', async () => {
    await renderReady()
    api.previewIncidentLlmText.mockRejectedValueOnce(new ApiError('x', 404, null, null, 'Incident not found'))
    api.listIncidents.mockResolvedValue({ items: [], total: 0 })
    pressPreview()
    expect(await screen.findByRole('alert')).toHaveTextContent('インシデントが見つかりません')
    await waitFor(() => expect(api.listIncidents).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'インシデント' })).toHaveValue(''))
  })
})
