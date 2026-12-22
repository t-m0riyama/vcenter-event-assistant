import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { NetworkError } from '../../api'
import { MUTATION_NETWORK_ERROR_MESSAGE } from '../../utils/errors'
import { AT, INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE, SNAPSHOT_ID } from '../../test/incidentFixtures'
import { IncidentLinkBatchButton, IncidentLinkButton, IncidentLinkDialogProvider, type LinkBatchItem } from './IncidentLinkDialog'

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
      link_results: { events: [], alerts: [], snapshots: [{ id: SNAPSHOT_ID, result: 'added', link_id: 1 }], logs: [] },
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
    api.createIncident.mockResolvedValue({ incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [], snapshots: unlinked, logs: [] } })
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
    api.createIncident.mockResolvedValue({ incident: INCIDENT_DETAIL, link_results: { events: [], alerts: [], snapshots: results, logs: [] } })
    const { onLinked, dialog } = renderButton()
    await submitLink(dialog, create)
    await dialog.findByRole('status')
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_ID, source, created: create })
  })

  it('ログで新しく作ったときも、紐付いたログを数えて結果を出し、知らせる（Issue #548）', async () => {
    const logSource = { kind: 'logs', items: [{ id: 7, occurred_at: AT }] } as const
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [], alerts: [], snapshots: [], logs: [{ id: 7, result: 'added', link_id: 3 }] },
    })
    const onLinked = vi.fn()
    render(
      <IncidentLinkDialogProvider active onLinked={onLinked}>
        <IncidentLinkButton source={logSource} />
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'インシデントに追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    await submitLink(dialog, true)
    expect(await dialog.findByRole('status')).toHaveTextContent('インシデントを作成しました。1 件を追加しました')
    expect(api.createIncident).toHaveBeenCalledWith({ title: '件名', logs: [{ id: 7, occurred_at: AT }] })
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_ID, source: logSource, created: true })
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

describe('まとめて追加する（Issue #544）', () => {
  const events = { kind: 'events', items: [{ id: 1, occurred_at: '2026-03-22T00:10:00Z' }], label: '障害パターン' } as const
  const alerts = { kind: 'alerts', items: [{ id: 2, occurred_at: '2026-03-22T00:20:00Z' }], label: 'CPU 高負荷' } as const
  const batch: LinkBatchItem[] = [
    { source: events, summary: '障害パターン「A」', notice: '22 件のうち、先頭の 20 件を追加します' },
    { source: alerts, summary: '最初の兆候「B」' },
  ]
  const BatchButton = () => <IncidentLinkBatchButton batch={batch}>まとめて追加</IncidentLinkBatchButton>

  beforeEach(() => {
    vi.clearAllMocks()
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
  })

  it('新しく作るときは 1 件目と一緒に作り、2 件目以降を作ったインシデントへ順に追加する', async () => {
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [{ id: 1, result: 'added', link_id: 1 }], alerts: [], snapshots: [], logs: [] },
    })
    api.addIncidentLinks.mockResolvedValue({ added: 1, results: [{ id: 2, result: 'added', link_id: 2 }] })
    const onLinked = vi.fn()
    render(<IncidentLinkDialogProvider active onLinked={onLinked}><BatchButton /></IncidentLinkDialogProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'まとめて追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加', description: '障害パターン「A」 最初の兆候「B」' }))
    expect(dialog.getByText('1. 「障害パターン」: 22 件のうち、先頭の 20 件を追加します')).toBeInTheDocument()
    await submitLink(dialog, true)
    expect(await dialog.findByRole('status')).toHaveTextContent('インシデントを作成しました。選んだ 2 件の候補は、すべてインシデントに紐付いています。')
    expect(api.createIncident).toHaveBeenCalledExactlyOnceWith({ title: '件名', events: events.items })
    expect(api.addIncidentLinks).toHaveBeenCalledExactlyOnceWith(INCIDENT_DETAIL.id, alerts)
    expect(onLinked.mock.calls).toEqual([
      [{ incidentId: INCIDENT_DETAIL.id, source: events, created: true }],
      [{ incidentId: INCIDENT_DETAIL.id, source: alerts, created: false }],
    ])
  })

  it('1 件目で失敗したら何も紐付けず、入力を残して理由を出す', async () => {
    api.addIncidentLinks.mockRejectedValue(new Error('失敗しました'))
    const onLinked = vi.fn()
    render(<IncidentLinkDialogProvider active onLinked={onLinked}><BatchButton /></IncidentLinkDialogProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'まとめて追加' }))
    const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
    await submitLink(dialog, false)
    expect(await dialog.findByRole('alert')).toHaveTextContent('失敗しました')
    expect(api.addIncidentLinks).toHaveBeenCalledTimes(1)
    expect(onLinked).not.toHaveBeenCalled()
    expect(dialog.getByRole('button', { name: '追加' })).toBeInTheDocument()
  })

  const openBatch = (onSubmitted = vi.fn(), onCreated?: () => boolean) => {
    const onLinked = vi.fn()
    const view = render(
      <IncidentLinkDialogProvider active onLinked={onLinked}>
        <IncidentLinkBatchButton batch={batch} onSubmitted={onSubmitted} onCreated={onCreated}>まとめて追加</IncidentLinkBatchButton>
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'まとめて追加' }))
    return { view, onLinked, onSubmitted, dialog: within(screen.getByRole('dialog', { name: 'インシデントに追加' })) }
  }

  it('どれも紐付かなかったときは「追加しました」と言わず、候補ごとの理由を出す', async () => {
    api.addIncidentLinks
      .mockResolvedValueOnce({ added: 0, results: [{ id: 1, result: 'not_found' }] })
      .mockResolvedValueOnce({ added: 0, results: [{ id: 2, result: 'limit_exceeded' }] })
    const { dialog, onLinked, onSubmitted } = openBatch()
    await submitLink(dialog, false)
    const status = await dialog.findByRole('status')
    expect(status).toHaveTextContent('選んだ 2 件の候補は、どれもインシデントに紐付いていません。')
    expect(status).not.toHaveTextContent('追加しました')
    expect(dialog.getByText('1. 「障害パターン」: 1 件は見つかりませんでした')).toBeVisible()
    expect(dialog.getByText('2. 「CPU 高負荷」: 1 件は紐付けの上限を超えています')).toBeVisible()
    expect(onLinked).not.toHaveBeenCalled()
    // 送った（応答があった）ので、選択は空にさせる。
    expect(onSubmitted).toHaveBeenCalledOnce()
  })

  it('一部だけ紐付いたとき（すでに紐付いている分も紐付いたと数える）は件数を分けて出す', async () => {
    api.addIncidentLinks
      .mockResolvedValueOnce({ added: 0, results: [{ id: 1, result: 'already_linked' }] })
      .mockResolvedValueOnce({ added: 0, results: [{ id: 2, result: 'no_result' }] })
    const { dialog } = openBatch()
    await submitLink(dialog, false)
    expect(await dialog.findByRole('status')).toHaveTextContent('選んだ 2 件のうち 1 件の候補がインシデントに紐付いています。')
    expect(dialog.getByText('1. 「障害パターン」: 1 件はすでに紐付いています')).toBeVisible()
    expect(dialog.getByText('2. 「CPU 高負荷」: 1 件には保存した結果がありません')).toBeVisible()
  })

  it('新しく作るときに 1 件目（作成）で失敗したら、インシデントは作られず、残りも送らない', async () => {
    api.createIncident.mockRejectedValue(new Error('作成に失敗しました'))
    const onCreated = vi.fn(() => true)
    const { dialog, onLinked, onSubmitted } = openBatch(vi.fn(), onCreated)
    await submitLink(dialog, true)
    expect(await dialog.findByRole('alert')).toHaveTextContent('作成に失敗しました')
    expect(api.createIncident).toHaveBeenCalledOnce()
    expect(api.addIncidentLinks).not.toHaveBeenCalled()
    expect(onCreated).not.toHaveBeenCalled()
    expect(onLinked).not.toHaveBeenCalled()
    expect(onSubmitted).not.toHaveBeenCalled()
    expect(dialog.getByRole('button', { name: '作成' })).toBeInTheDocument()
  })

  it('新しく作ったあと 2 件目が通信断で失敗したら、作成を知らせ、反映が分からない旨を出して送り直させない', async () => {
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [{ id: 1, result: 'added', link_id: 1 }], alerts: [], snapshots: [], logs: [] },
    })
    api.addIncidentLinks.mockRejectedValue(new NetworkError(new TypeError('Failed to fetch'), true))
    const { dialog, onLinked, onSubmitted } = openBatch()
    await submitLink(dialog, true)
    expect(await dialog.findByRole('status')).toHaveTextContent(
      'インシデントを作成しました。選んだ 2 件のうち 1 件の候補がインシデントに紐付いています。途中で失敗したため、残りの候補は送っていません。',
    )
    expect(dialog.getByText(`2. 「CPU 高負荷」: 送信に失敗しました。${MUTATION_NETWORK_ERROR_MESSAGE}`)).toBeVisible()
    expect(MUTATION_NETWORK_ERROR_MESSAGE).toContain('反映されたかはわかりません')
    expect(dialog.queryByRole('button', { name: '作成' })).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
    expect(onLinked).toHaveBeenCalledExactlyOnceWith({ incidentId: INCIDENT_DETAIL.id, source: events, created: true })
    expect(onSubmitted).toHaveBeenCalledOnce()
  })

  it('送っている途中でパネルが外れたら、残りの候補を送らない', async () => {
    let resolveFirst!: (value: unknown) => void
    api.addIncidentLinks.mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve }))
    const { dialog, view } = openBatch()
    await submitLink(dialog, false)
    expect(api.addIncidentLinks).toHaveBeenCalledOnce()
    view.unmount()
    await act(async () => resolveFirst({ added: 1, results: [{ id: 1, result: 'added', link_id: 1 }] }))
    expect(api.addIncidentLinks).toHaveBeenCalledOnce()
  })
})

it('同じ名前の候補は番号で見分け、2 件目で失敗したらどちらが追加できたかを分けて出す（Issue #544）', async () => {
  vi.clearAllMocks()
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
  api.listIncidents.mockResolvedValue(INCIDENT_LIST)
  api.addIncidentLinks
    .mockResolvedValueOnce({ added: 1, results: [{ id: 1, result: 'added', link_id: 1 }] })
    .mockRejectedValueOnce(new Error('失敗しました'))
  const same = (id: number) => ({ kind: 'events', items: [{ id, occurred_at: '2026-03-22T00:10:00Z' }], label: '同じパターン' }) as const
  const batch: LinkBatchItem[] = [
    { source: same(1), summary: '障害パターン「同じパターン」・esx-1' },
    { source: same(2), summary: '障害パターン「同じパターン」・esx-2' },
  ]
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<IncidentLinkDialogProvider active><IncidentLinkBatchButton batch={batch}>まとめて追加</IncidentLinkBatchButton></IncidentLinkDialogProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'まとめて追加' }))
  const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
  await submitLink(dialog, false)
  expect(await dialog.findByRole('status')).toHaveTextContent('選んだ 2 件のうち 1 件の候補がインシデントに紐付いています。途中で失敗したため、残りの候補は送っていません。')
  expect(dialog.getByText('1. 「同じパターン」: 1 件を追加しました')).toBeVisible()
  expect(dialog.getByText('2. 「同じパターン」: 送信に失敗しました。失敗しました')).toBeVisible()
  // 上の一覧も番号付きで、結果の番号と対応する。
  expect(dialog.getAllByRole('list')[0].tagName).toBe('OL')
  expect(errors).not.toHaveBeenCalledWith(expect.stringContaining('same key'), expect.anything(), expect.anything())
  errors.mockRestore()
})

describe('通知と発火時の材料をまとめて紐付ける（Issue #577 の PR F2b-2）', () => {
  const alertSource = { kind: 'alerts', items: [{ id: 42, occurred_at: AT }] } as const
  const evidence = { snapshotId: SNAPSHOT_ID, linkable: true }
  const alertResult = (result: string) => ({ added: 1, results: [{ id: 42, result }] })
  const snapshotResult = (result: string) => ({ added: 1, results: [{ id: SNAPSHOT_ID, result }] })

  beforeEach(() => {
    // mockResolvedValueOnce の使い残しを次のテストへ持ち越さない
    for (const mock of Object.values(api)) mock.mockReset()
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
    api.listIncidents.mockResolvedValue(INCIDENT_LIST)
  })

  const open = (props: { evidence?: { snapshotId: string; linkable: boolean } } = { evidence }) => {
    const onLinked = vi.fn()
    const view = render(
      <IncidentLinkDialogProvider active onLinked={onLinked}>
        <IncidentLinkButton source={{ ...alertSource, items: [...alertSource.items] }} {...props} />
      </IncidentLinkDialogProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'インシデントに追加' }))
    return { ...view, onLinked, dialog: within(screen.getByRole('dialog', { name: 'インシデントに追加' })) }
  }

  it('作成は 1 本の要求に材料の ID も入れ、結果を通知と材料で分けて書く', async () => {
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [], alerts: alertResult('added').results, snapshots: snapshotResult('added').results, logs: [] },
    })
    const { dialog, onLinked } = open()
    await submitLink(dialog, true)
    expect(await dialog.findByRole('status')).toHaveTextContent('インシデントを作成しました。通知: 1 件を追加しました。発火時の材料: 追加しました')
    expect(api.createIncident).toHaveBeenCalledExactlyOnceWith({ title: '件名', alerts: alertSource.items, snapshot_ids: [SNAPSHOT_ID] })
    expect(api.addIncidentLinks).not.toHaveBeenCalled()
    expect(onLinked).toHaveBeenCalledOnce()
  })

  it('追加は通知を送った後に材料を 2 本目として送り、知らせは 1 回だけにする', async () => {
    api.addIncidentLinks.mockResolvedValueOnce(alertResult('added')).mockResolvedValueOnce(snapshotResult('already_linked'))
    const { dialog, onLinked } = open()
    await submitLink(dialog, false)
    expect(await dialog.findByRole('status')).toHaveTextContent('通知: 1 件を追加しました。発火時の材料: すでに紐付いています')
    expect(api.addIncidentLinks.mock.calls).toEqual([
      [INCIDENT_ID, alertSource], [INCIDENT_ID, { kind: 'snapshots', ids: [SNAPSHOT_ID] }],
    ])
    expect(onLinked).toHaveBeenCalledOnce()
  })

  it.each([['追加', false], ['作成', true]] as const)('%sで通知が紐付かず材料だけが紐付いても、紐付いたと数える', async (_name, create) => {
    api.addIncidentLinks.mockResolvedValueOnce(alertResult('not_found')).mockResolvedValueOnce(snapshotResult('added'))
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL,
      link_results: { events: [], alerts: alertResult('not_found').results, snapshots: snapshotResult('added').results, logs: [] },
    })
    const { dialog, onLinked } = open()
    await submitLink(dialog, create)
    expect(await dialog.findByRole('status')).toHaveTextContent('通知: 1 件は見つかりませんでした。発火時の材料: 追加しました')
    expect(onLinked).toHaveBeenCalledOnce()
  })

  it('材料の 2 本目が失敗しても、通知は紐付いたことと失敗の理由を結果に書き、送り直させない', async () => {
    api.addIncidentLinks.mockResolvedValueOnce(alertResult('added')).mockRejectedValueOnce(new NetworkError(new TypeError('Failed to fetch'), true))
    const { dialog, onLinked } = open()
    await submitLink(dialog, false)
    const status = await dialog.findByRole('status')
    expect(status).toHaveTextContent(`通知: 1 件を追加しました。発火時の材料: 送信に失敗しました。${MUTATION_NETWORK_ERROR_MESSAGE}`)
    expect(dialog.queryByRole('alert')).toBeNull()
    expect(dialog.queryByRole('button', { name: '追加' })).toBeNull()
    expect(onLinked).toHaveBeenCalledOnce()
  })

  it('通知の 1 本目が失敗したら、材料は送らず理由を出す', async () => {
    api.addIncidentLinks.mockRejectedValueOnce(new Error('失敗の理由'))
    const { dialog, onLinked } = open()
    await submitLink(dialog, false)
    expect(await dialog.findByRole('alert')).toHaveTextContent('失敗の理由')
    expect(api.addIncidentLinks).toHaveBeenCalledOnce()
    expect(onLinked).not.toHaveBeenCalled()
  })

  it('通知の応答を待つ間にパネルが外れたら、材料は送らない', async () => {
    let finish: (value: unknown) => void = () => {}
    api.addIncidentLinks.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    const { dialog, unmount, onLinked } = open()
    await submitLink(dialog, false)
    unmount()
    await act(async () => { finish(alertResult('added')) })
    expect(api.addIncidentLinks).toHaveBeenCalledOnce()
    expect(onLinked).toHaveBeenCalledOnce()
  })

  it('送信中にダイアログだけが閉じられても（Esc の二度押し）、材料まで送って結果を見せる', async () => {
    let finish: (value: unknown) => void = () => {}
    api.addIncidentLinks.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
      .mockResolvedValueOnce(snapshotResult('added'))
    const { dialog } = open()
    await submitLink(dialog, false)
    // 取り消せない cancel の後の close を真似る
    const closeByBrowser = () => {
      const element = screen.getByRole<HTMLDialogElement>('dialog')
      element.close()
      fireEvent(element, new Event('close'))
    }
    closeByBrowser()
    await act(async () => { finish(alertResult('added')) })
    expect(api.addIncidentLinks).toHaveBeenCalledTimes(2)
    expect(within(screen.getByRole('dialog')).getByRole('status')).toHaveTextContent('通知: 1 件を追加しました。発火時の材料: 追加しました')
    closeByBrowser()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('材料が残っていない（no_result）ときは、材料に合った文で書く', async () => {
    api.addIncidentLinks.mockResolvedValueOnce(alertResult('added')).mockResolvedValueOnce(snapshotResult('no_result'))
    const { dialog } = open()
    await submitLink(dialog, false)
    const status = await dialog.findByRole('status')
    expect(status).toHaveTextContent('発火時の材料: 材料が残っていないため、紐付けませんでした')
    expect(status).not.toHaveTextContent('保存した結果')
  })

  it.each([['追加', false], ['作成', true]] as const)('%sで、材料の行があっても紐付けを受け付けないときは、材料を送らず結果に書く', async (_name, create) => {
    api.addIncidentLinks.mockResolvedValue(alertResult('added'))
    api.createIncident.mockResolvedValue({
      incident: INCIDENT_DETAIL, link_results: { events: [], alerts: alertResult('added').results, snapshots: [], logs: [] },
    })
    const { dialog } = open({ evidence: { snapshotId: SNAPSHOT_ID, linkable: false } })
    await submitLink(dialog, create)
    expect(await dialog.findByRole('status')).toHaveTextContent('通知: 1 件を追加しました。発火時の材料は紐付けませんでした')
    if (create) expect(api.createIncident).toHaveBeenCalledWith({ title: '件名', alerts: alertSource.items })
    else expect(api.addIncidentLinks).toHaveBeenCalledOnce()
  })

  it('材料の行の無い通知では、材料についての文を出さない', async () => {
    api.addIncidentLinks.mockResolvedValue(alertResult('added'))
    const { dialog } = open({})
    await submitLink(dialog, false)
    expect((await dialog.findByRole('status')).textContent).toBe('1 件を追加しました')
    expect(api.addIncidentLinks).toHaveBeenCalledOnce()
  })
})
