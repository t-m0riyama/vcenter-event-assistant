import { act, fireEvent, render, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../api'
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

function withAuth(children: ReactNode, authEnabled: boolean) {
  const me = authEnabled ? { ...AUTH_DISABLED_ME, auth_enabled: true, username: 'alice', realm: 'local' } : AUTH_DISABLED_ME
  return (
    <AuthContext.Provider value={{ me, hasRole: () => true, logout: async () => {}, refresh: async () => {} }}>
      {children}
    </AuthContext.Provider>
  )
}

async function renderReady(authEnabled = true) {
  render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} />, authEnabled))
  await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })
  fireEvent.change(screen.getByRole('combobox', { name: 'インシデント' }), { target: { value: INCIDENT_ID } })
}

/** 応答を止めておける要求。 */
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('TimelineLlmSummary', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.previewIncidentLlmText.mockResolvedValue(PREVIEW)
  })

  it('解決済みを含むインシデントから選び、既定は「対象を絞らない」でプレビューを作る', async () => {
    await renderReady()
    expect(api.listIncidents).toHaveBeenCalledWith(expect.objectContaining({ statuses: ['open', 'monitoring', 'resolved'] }))
    expect(screen.getByRole('radio', { name: '対象を絞らない' })).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    await screen.findByRole('region', { name: '送る内容の確認' })
    expect(api.previewIncidentLlmText).toHaveBeenCalledExactlyOnceWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'all' }, expect.any(AbortSignal),
    )
  })

  it('送る内容と元の名前の対応を分けて出し、元の名前は送る内容の欄に出さない', async () => {
    await renderReady()
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    const sent = within(await screen.findByRole('region', { name: 'LLM に送る内容' }))
    const map = within(screen.getByRole('region', { name: 'トークンと元の名前の対応（LLM には送りません）' }))
    expect(sent.getByText(HOST_TOKEN, { selector: 'mark' })).toBeInTheDocument()
    expect(sent.queryByText(new RegExp(ORIGINAL_HOST))).toBeNull()
    expect(map.getByRole('cell', { name: ORIGINAL_HOST })).toBeInTheDocument()
    expect(map.getByRole('cell', { name: HOST_TOKEN })).toBeInTheDocument()
    // 見積もりのトークン数は出すが、金額は出さない。種別をそのまま送ることを送る内容の近くに書く。
    const review = screen.getByRole('region', { name: '送る内容の確認' })
    expect(review).toHaveTextContent('見積もりの入力トークン数: 1,234（上限 8,000）')
    expect(review.textContent).not.toMatch(/円|\$|USD|料金/)
    expect(review).toHaveTextContent('イベントの種別は置き換えずにそのまま送ります')
    expect(review).toHaveTextContent('1 回だけ')
  })

  it('期間の切り詰め・送らなかった vCenter と対象・省いた区画・写しだけを出す', async () => {
    api.previewIncidentLlmText.mockResolvedValue({
      ...PREVIEW,
      target_scope: 'linked',
      period_clipped_from: '2025-12-01T00:00:00Z',
      vcenters_dropped: [DROPPED_VCENTER_ID],
      targets_dropped: [{ vcenter_id: VCENTER_ID, entity_moid: 'host-9', entity_name: 'esx-dropped' }],
      unidentified_copies: 2,
      omitted_sections: [{ vcenter_id: VCENTER_ID, entity_moid: null }],
      unreadable_saved_results: 1,
      copies_only: true,
      estimated_input_tokens: 9000,
      token_trimmed: { timelines: 1, saved_results: 2 },
    })
    await renderReady()
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    const review = await screen.findByRole('region', { name: '送る内容の確認' })
    for (const text of [
      '90 日を超えるため', '送らなかった vCenter: vc-branch', '送らなかった対象: esx-dropped', '対象を特定できない写し 2 件',
      '行数が多すぎて省いた区画: 1', '区画 1 件と保存した結果 2 件を外しました', '読めなかった保存の結果 1 件',
      '写しと保存した結果だけで作りました', '上限を超えています',
    ]) expect(review).toHaveTextContent(text)
  })

  it('対象の範囲を切り替えると、古いプレビューを捨てて作り直す', async () => {
    await renderReady()
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    await screen.findByRole('region', { name: '送る内容の確認' })
    const next = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(next.promise)
    fireEvent.click(screen.getByRole('radio', { name: '紐付いた対象に絞る' }))
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
    expect(api.previewIncidentLlmText).toHaveBeenLastCalledWith(
      INCIDENT_ID, { kind: 'investigation_summary', target_scope: 'linked' }, expect.any(AbortSignal),
    )
    await act(async () => next.resolve({ ...PREVIEW, target_scope: 'linked' }))
    expect(await screen.findByRole('region', { name: '送る内容の確認' })).toHaveTextContent('紐付いた対象に絞る')
  })

  it('インシデントや種類を変えたら、前のプレビューを捨てて遅れた応答も出さない', async () => {
    await renderReady()
    const late = deferred<typeof PREVIEW>()
    api.previewIncidentLlmText.mockReturnValueOnce(late.promise)
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    fireEvent.change(screen.getByRole('combobox', { name: '種類' }), { target: { value: 'report_draft' } })
    await act(async () => late.resolve(PREVIEW))
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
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
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('紐付いた対象がありません')
    expect(screen.queryByRole('region', { name: '送る内容の確認' })).toBeNull()
  })

  it('認証が無効なら、後のプレビューが前を無効にすることを書く', async () => {
    await renderReady(false)
    fireEvent.click(screen.getByRole('button', { name: '送る内容を確かめる' }))
    expect(await screen.findByRole('region', { name: '送る内容の確認' }))
      .toHaveTextContent('後に作ったプレビューが前のプレビューを無効にします')
  })

  it('インシデントの一覧を読めなければ理由と再試行を出す', async () => {
    api.listIncidents.mockRejectedValueOnce(new ApiError('一覧を読めませんでした。', 500, null))
    render(withAuth(<TimelineLlmSummary vcenters={VCENTERS} />, true))
    expect(await screen.findByRole('alert')).toHaveTextContent('一覧を読めませんでした。')
    fireEvent.click(screen.getByRole('button', { name: 'インシデントの一覧を再試行' }))
    expect(await screen.findByRole('option', { name: new RegExp(INCIDENT_TITLE) })).toBeInTheDocument()
  })
})
