import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE, SNAPSHOT_ID } from '../../test/incidentFixtures'
import { IncidentLinkButton, IncidentLinkDialogProvider } from './IncidentLinkDialog'

const api = vi.hoisted(() => ({
  listIncidents: vi.fn(),
  createIncident: vi.fn(),
  addIncidentLinks: vi.fn(),
}))

vi.mock('../../api/incidents', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/incidents')>(),
  ...api,
}))

const source = { kind: 'snapshots', ids: [SNAPSHOT_ID] } as const

async function submitLink(dialog: ReturnType<typeof within>, create: boolean) {
  if (create) {
    fireEvent.change(dialog.getByRole('combobox', { name: '追加先' }), { target: { value: 'new' } })
    fireEvent.change(dialog.getByRole('textbox', { name: '件名' }), { target: { value: '件名' } })
    fireEvent.click(dialog.getByRole('button', { name: '作成' }))
  } else {
    await dialog.findByRole('option', { name: INCIDENT_TITLE })
    fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
    fireEvent.click(dialog.getByRole('button', { name: '追加' }))
  }
}

describe('IncidentLinkDialogProvider の onLinked', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
    api.addIncidentLinks.mockResolvedValue({ added: 1, results: [{ id: SNAPSHOT_ID, result: 'added', link_id: 1 }] })
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [], alerts: [], snapshots: [{ id: SNAPSHOT_ID, result: 'added', link_id: 1 }] },
    })
  })

  const renderButton = (onLinked = vi.fn(), onCreated?: () => boolean) => {
    render(
      <IncidentLinkDialogProvider active onLinked={onLinked}>
        <IncidentLinkButton source={source} onCreated={onCreated} />
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'インシデントに追加' }))
    return { onLinked, dialog: within(screen.getByRole('dialog', { name: 'インシデントに追加' })) }
  }

  it('既存のインシデントへの追加が成功したら知らせる', async () => {
    const { onLinked, dialog } = renderButton()
    await dialog.findByRole('option', { name: INCIDENT_TITLE })
    fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
    expect(onLinked).not.toHaveBeenCalled()
    fireEvent.click(dialog.getByRole('button', { name: '追加' }))
    await dialog.findByRole('status')
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_ID, source, created: false })
  })

  it('送信の途中で onLinked が替わっても、開いたときの onLinked に知らせる', async () => {
    const opened = vi.fn()
    const latest = vi.fn()
    const view = render(
      <IncidentLinkDialogProvider active onLinked={opened}>
        <IncidentLinkButton source={source} />
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'インシデントに追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    await dialog.findByRole('option', { name: INCIDENT_TITLE })
    fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
    // 開いたあとに調査が替わり、パネルが新しい onLinked で描き直される。
    view.rerender(
      <IncidentLinkDialogProvider active onLinked={latest}>
        <IncidentLinkButton source={source} />
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(dialog.getByRole('button', { name: '追加' }))
    await dialog.findByRole('status')
    expect(opened).toHaveBeenCalledOnce()
    expect(latest).not.toHaveBeenCalled()
  })

  it('新しく作ったときも、onCreated より先に知らせる', async () => {
    const calls: string[] = []
    const onLinked = vi.fn(() => { calls.push('linked') })
    const { dialog } = renderButton(onLinked, () => {
      calls.push('created')
      return false
    })
    fireEvent.change(dialog.getByRole('combobox', { name: '追加先' }), { target: { value: 'new' } })
    fireEvent.change(dialog.getByRole('textbox', { name: '件名' }), { target: { value: '件名' } })
    fireEvent.click(dialog.getByRole('button', { name: '作成' }))
    await dialog.findByRole('status')
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_DETAIL.id, source, created: true })
    expect(calls).toEqual(['linked', 'created'])
  })

  it.each([
    ['追加', false],
    ['作成', true],
  ] as const)('%sで 1 件も紐付かなかった（見つからない・上限超え）ときは知らせない', async (_name, create) => {
    const unlinked = ['not_found', 'no_result', 'limit_exceeded'].map((result) => ({ id: SNAPSHOT_ID, result }))
    api.addIncidentLinks.mockResolvedValue({ added: 0, results: unlinked })
    api.createIncident.mockResolvedValue({ incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [], snapshots: unlinked } })
    const { onLinked, dialog } = renderButton()
    await submitLink(dialog, create)
    await dialog.findByRole('status')
    expect(onLinked).not.toHaveBeenCalled()
  })

  it.each([
    ['追加', false],
    ['作成', true],
  ] as const)('%sで失敗が混じっていても、すでに紐付いているものが 1 件あれば知らせる', async (_name, create) => {
    const results = [{ id: 'other', result: 'no_result' }, { id: SNAPSHOT_ID, result: 'already_linked' }]
    api.addIncidentLinks.mockResolvedValue({ added: 0, results })
    api.createIncident.mockResolvedValue({ incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [], snapshots: results } })
    const { onLinked, dialog } = renderButton()
    await submitLink(dialog, create)
    await dialog.findByRole('status')
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_ID, source, created: create })
  })

  it('送信に失敗したときは知らせない', async () => {
    api.addIncidentLinks.mockRejectedValue(new Error('失敗しました'))
    const { onLinked, dialog } = renderButton()
    await dialog.findByRole('option', { name: INCIDENT_TITLE })
    fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
    fireEvent.click(dialog.getByRole('button', { name: '追加' }))
    await dialog.findByRole('alert')
    expect(onLinked).not.toHaveBeenCalled()
  })
})
