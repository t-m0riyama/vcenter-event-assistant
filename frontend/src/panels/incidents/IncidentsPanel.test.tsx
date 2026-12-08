/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Role } from '../../api/schemas'
import type { IncidentList } from '../../api/schemas/incidents'
import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { INCIDENT_DETAIL, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { IncidentsPanel } from './IncidentsPanel'

const api = vi.hoisted(() => ({ listIncidents: vi.fn(), createIncident: vi.fn() }))

vi.mock('../../api/incidents', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidents')>(),
  ...api,
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

const row = INCIDENT_LIST.items[0]
const listOf = (title: string, total = 1): IncidentList => ({ items: [{ ...row, id: crypto.randomUUID(), title }], total })

function panel(active = true, role: Role = 'viewer') {
  return (
    <AuthContext.Provider value={{
      me: { ...AUTH_DISABLED_ME, role },
      hasRole: () => role !== 'viewer',
      logout: vi.fn(),
      refresh: vi.fn(),
    }}>
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <IncidentsPanel active={active} canRunDiagnostics={false} onOpenSnapshot={vi.fn()} />
      </TimeZoneContext.Provider>
    </AuthContext.Provider>
  )
}

const bottom = () => within(screen.getByRole('navigation', { name: 'ページ切り替え（下）' }))

describe('インシデントの一覧の状態', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
    window.history.replaceState(null, '', '#/incidents')
  })
  afterEach(() => {
    window.history.replaceState(null, '', '#/')
  })

  it('最初の応答が届くまでは空の文を出さず、読み込み中を示す', async () => {
    const first = deferred<IncidentList>()
    api.listIncidents.mockReturnValue(first.promise)
    const { container } = render(panel())
    expect(screen.queryByText('条件に一致するインシデントはありません')).not.toBeInTheDocument()
    expect(container.querySelector('.list-state')).toHaveAttribute('aria-busy', 'true')
    expect(screen.getByRole('button', { name: '検索' })).toBeInTheDocument()
    await act(async () => first.resolve({ items: [], total: 0 }))
    expect(screen.getByText('条件に一致するインシデントはありません')).toBeInTheDocument()
    expect(container.querySelector('.list-state')).not.toHaveAttribute('aria-busy')
  })

  it('取得の失敗は一覧の位置に理由と「再試行」を出し、取り直せる', async () => {
    api.listIncidents.mockRejectedValueOnce(new Error('incidents offline'))
    render(panel())
    expect(await screen.findByRole('alert')).toHaveTextContent('インシデントを取得できませんでした。incidents offline')
    expect(screen.queryByText('条件に一致するインシデントはありません')).not.toBeInTheDocument()
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByRole('link', { name: INCIDENT_TITLE })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('紐付けの件数に、出力の報告書と同じ順でログの件数を含める（Issue #548）', async () => {
    api.listIncidents.mockResolvedValueOnce({ items: [{ ...row, event_count: 2, alert_count: 1, log_count: 3, snapshot_count: 0 }], total: 1 })
    render(panel())
    const tr = (await screen.findByRole('link', { name: INCIDENT_TITLE })).closest('tr')!
    expect(tr).toHaveTextContent('イベント 2 / 通知 1 / ログ 3 / スナップショット 0')
    // 狭い幅では区切りの間でだけ折り返す（「ログ」と「3」を別の行に分けない）。種類ごとに 1 つのまとまりで出す。
    expect(['イベント 2 /', '通知 1 /', 'ログ 3 /', 'スナップショット 0'].map((text) => within(tr).getByText(text).className))
      .toEqual(Array(4).fill('incident-link-count'))
  })

  it('状態を変えた取得が失敗したら前の一覧を消し、件数を出さない', async () => {
    api.listIncidents.mockResolvedValueOnce(INCIDENT_LIST)
    render(panel())
    await screen.findByRole('link', { name: INCIDENT_TITLE })
    api.listIncidents.mockRejectedValueOnce(new Error('incidents offline'))
    fireEvent.change(screen.getByRole('combobox', { name: '状態' }), { target: { value: 'resolved' } })
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: INCIDENT_TITLE })).not.toBeInTheDocument()
  })

  it('一覧に戻ったときは一覧を残したまま取り直し、失敗しても残して取得した時刻を示す', async () => {
    api.listIncidents.mockResolvedValueOnce(INCIDENT_LIST)
    const { rerender, container } = render(panel())
    await screen.findByRole('link', { name: INCIDENT_TITLE })
    rerender(panel(false))
    const back = deferred<IncidentList>()
    api.listIncidents.mockReturnValueOnce(back.promise)
    rerender(panel(true))
    expect(api.listIncidents).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('link', { name: INCIDENT_TITLE })).toBeInTheDocument()
    expect(container.querySelector('.list-state')).toHaveAttribute('aria-busy', 'true')
    await act(async () => back.reject(new Error('incidents offline')))
    expect(screen.getByRole('alert')).toHaveTextContent(/表示中の一覧は .* に取得したものです。/)
    expect(screen.getByRole('link', { name: INCIDENT_TITLE })).toBeInTheDocument()
    expect(bottom().getByText('全 — 件')).toBeInTheDocument()
  })

  it('表示していない間に届いた応答で一覧を書き換えない', async () => {
    const pending = deferred<IncidentList>()
    api.listIncidents.mockReturnValueOnce(pending.promise)
    const { rerender } = render(panel())
    rerender(panel(false))
    expect(api.listIncidents.mock.calls[0][0].signal.aborted).toBe(true)
    api.listIncidents.mockResolvedValueOnce(listOf('戻ったときの一覧'))
    await act(async () => pending.resolve(listOf('隠れている間の応答')))
    rerender(panel(true))
    expect(await screen.findByRole('link', { name: '戻ったときの一覧' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '隠れている間の応答' })).not.toBeInTheDocument()
  })

  it('件数が減って今のページが範囲の外になったら、空の文を出さずに最後のページへ戻す', async () => {
    api.listIncidents.mockImplementation(({ offset }: { offset: number }) =>
      Promise.resolve(offset === 0 ? listOf('1 ページ目', 51) : listOf('2 ページ目', 51)))
    const { rerender } = render(panel())
    await screen.findByRole('link', { name: '1 ページ目' })
    fireEvent.click(bottom().getByRole('button', { name: '次へ' }))
    await screen.findByRole('link', { name: '2 ページ目' })

    // 詳細で解決にして、未解決の一覧から 1 件減った
    rerender(panel(false))
    const corrected = deferred<IncidentList>()
    api.listIncidents.mockImplementation(({ offset }: { offset: number }) =>
      offset === 0 ? corrected.promise : Promise.resolve({ items: [], total: 50 }))
    rerender(panel(true))
    await waitFor(() => expect(api.listIncidents).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 })))
    expect(screen.queryByText('条件に一致するインシデントはありません')).not.toBeInTheDocument()
    await act(async () => corrected.resolve(listOf('1 ページ目', 50)))
    expect(screen.getByRole('link', { name: '1 ページ目' })).toBeInTheDocument()
  })

  it('作成の途中で一覧を離れ、終わる前に戻ったら、戻ったときの取得に頼らず作成の後に取り直す', async () => {
    api.listIncidents.mockResolvedValueOnce(INCIDENT_LIST)
    const created = deferred<unknown>()
    api.createIncident.mockReturnValue(created.promise)
    const { rerender } = render(panel(true, 'operator'))
    await screen.findByRole('link', { name: INCIDENT_TITLE })
    fireEvent.click(screen.getByRole('button', { name: 'インシデントを作る' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントを作る' }))
    fireEvent.change(dialog.getByRole('textbox', { name: '件名' }), { target: { value: '新しい件名' } })
    fireEvent.click(dialog.getByRole('button', { name: '作成' }))

    // 送信中に別のタブへ移り、作成が終わる前に戻る（戻ったときの取得は作成の前の一覧を返す）
    rerender(panel(false, 'operator'))
    const beforeCreate = deferred<IncidentList>()
    api.listIncidents.mockReturnValueOnce(beforeCreate.promise)
    rerender(panel(true, 'operator'))
    expect(api.listIncidents).toHaveBeenCalledTimes(2)

    api.listIncidents.mockResolvedValueOnce(listOf('新しい件名', 2))
    await act(async () => created.resolve({ incident: { ...INCIDENT_DETAIL, id: crypto.randomUUID(), title: '新しい件名' }, link_results: { events: [], alerts: [], snapshots: [], logs: [] } }))
    await act(async () => beforeCreate.resolve(INCIDENT_LIST))
    expect(api.listIncidents).toHaveBeenCalledTimes(3)
    expect(await screen.findByRole('link', { name: '新しい件名' })).toBeInTheDocument()
  })
})
