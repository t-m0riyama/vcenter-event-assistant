import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { useEffect, useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../../api'
import { incidentTimelineManualSnapshotListItemSchema, type IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import type { useTimelineSnapshots } from '../../hooks/useTimelineSnapshots'
import { IncidentLinkDialogProvider } from '../incidents/IncidentLinkDialog'
import type { SnapshotOpen } from './TimelineEvidenceView'
import { TimelineSnapshotSection } from './TimelineSnapshotSection'

vi.mock('../../api', async (importOriginal) => ({ ...(await importOriginal<typeof import('../../api')>()), apiGet: vi.fn() }))

const item = (id: string, note: string, extra: Partial<IncidentTimelineManualSnapshotListItem> = {}) => ({
  snapshot_id: id, operator_note: note, from: '2026-03-01T00:00:00Z', to: '2026-03-01T01:00:00Z',
  timestamp_utc: '2026-03-01T00:00:00Z', created_at: '2026-03-01T00:00:00Z', snapshot_kind: 'auto',
  has_result: false, capture_status: null, capture_error: null, evidence_saved: false, ...extra,
}) as IncidentTimelineManualSnapshotListItem

function show(
  items: IncidentTimelineManualSnapshotListItem[], selectedId: string | null = null, open = true,
) {
  const snapshots = {
    open, setOpen: vi.fn(), items, listLoaded: true, listFailed: false, selectedId, select: vi.fn(),
    operatorNote: '', setOperatorNote: vi.fn(), saving: false, save: vi.fn(),
  } as unknown as ReturnType<typeof useTimelineSnapshots>
  // TimelinePanel の開く頼みの入口（一覧の行・インシデントから。開くたびに n を進める）を真似る
  let openRequest: (id: string) => void = () => {}
  const register = (open: (id: string) => void) => { openRequest = open }
  function Host() {
    const [opened, setOpened] = useState<SnapshotOpen | null>(selectedId ? { id: selectedId, n: 1 } : null)
    useEffect(() => register((id) => setOpened((previous) => ({ id, n: (previous?.n ?? 0) + 1 }))), [])
    return (
      <TimelineSnapshotSection snapshots={snapshots} exportActivity={{ active: null, claim: vi.fn(), release: vi.fn() }} canSaveNow={false} timeZone="UTC"
        opened={opened} onOpen={(source) => openRequest(source.snapshot_id)} />
    )
  }
  const view = render(<IncidentLinkDialogProvider active><Host /></IncidentLinkDialogProvider>)
  return { ...view, openFromOutside: (id: string) => act(() => openRequest(id)) }
}
const row = (note: string) => screen.getByRole('button', { name: note }).closest('li')!

beforeEach(() => vi.clearAllMocks())

const evidence = {
  snapshot_id: '2', capture_status: 'complete', capture_error: null, fired_at: '2026-03-01T00:00:00Z',
  captured_at: '2026-03-01T00:01:00Z', has_material: true, lines: ['- 材料の状態: 集めました。'],
}

describe('スナップショットの発火時の材料（Issue #577 の PR F2b）', () => {
  it('材料の状態の印を出し、集めていない理由を見せる', () => {
    show([
      item('1', '手動', { snapshot_kind: 'manual', has_result: true }),
      item('2', '途中', { capture_status: 'pending' }),
      item('3', '一部', { capture_status: 'partial', evidence_saved: true, capture_error: '一時的な失敗: やり直します' }),
      item('4', '完了', { capture_status: 'complete', has_result: true, evidence_saved: true }),
      item('5', '上限', { capture_status: 'skipped', capture_error: '上限: 材料は全体で 24 時間に 50 件まで' }),
      item('6', '失敗', { capture_status: 'failed', capture_error: '期限切れ: 材料なし' }),
      item('7', '消えた', { capture_status: 'complete' }),
      item('8', '失敗で残った', { capture_status: 'failed', evidence_saved: true }),
    ])
    expect(row('手動')).toHaveTextContent('結果あり')
    expect(row('手動')).not.toHaveTextContent(/材料|集め/)
    expect(within(row('途中')).getByText('集めています')).toHaveClass('timeline-snapshots__badge', 'timeline-snapshots__badge--warning')
    // 理由があっても、状態が partial なら「集めています」（理由を失敗と読まない）。
    expect(row('一部')).toHaveTextContent('集めています')
    expect(row('一部')).not.toHaveTextContent('集めきれませんでした')
    // 材料の行が残っていても「材料あり」とは言わない（どの節も集めていない行でも残る）。
    // 終わったのは収集で、材料があるとは言わない。色は中立
    expect(within(row('完了')).getByText('収集は終わりました')).toHaveClass('timeline-snapshots__badge--neutral')
    expect(row('完了')).not.toHaveTextContent('集め終えました')
    expect(row('完了')).not.toHaveTextContent('材料あり')
    expect(row('失敗で残った')).toHaveTextContent('集めきれませんでした')
    expect(row('上限')).toHaveTextContent('集めていません')
    expect(within(row('上限')).getByText('上限: 材料は全体で 24 時間に 50 件まで')).toBeVisible()
    expect(row('失敗')).toHaveTextContent('集めきれませんでした')
    expect(within(row('消えた')).getByText('材料は残っていません')).toHaveClass('timeline-snapshots__badge--warning')
  })

  it('インシデントのボタンは、サーバの linkable で出す（状態からは組み立てない）', () => {
    show([
      item('1', '手動の結果なし', { snapshot_kind: 'manual' }),
      item('2', '途中', { capture_status: 'pending', linkable: true }),
      item('3', '受け付けない完了', { capture_status: 'complete', evidence_saved: true, linkable: false }),
      item('4', '受け付ける失敗', { capture_status: 'failed', linkable: true }),
      item('5', '上限', { capture_status: 'skipped', linkable: false }),
      item('6', '古いサーバで結果あり', { snapshot_kind: 'manual', has_result: true }),
    ])
    const linkable = (note: string) => within(row(note)).queryByRole('button', { name: 'インシデントに追加' }) !== null
    expect(linkable('手動の結果なし')).toBe(false)
    expect(linkable('途中')).toBe(true)
    expect(linkable('受け付けない完了')).toBe(false)
    expect(linkable('受け付ける失敗')).toBe(true)
    expect(linkable('上限')).toBe(false)
    expect(linkable('古いサーバで結果あり')).toBe(true)
  })

  it('選んだ行の材料を、区画を閉じていても出す', async () => {
    vi.mocked(apiGet).mockResolvedValue({
      snapshot_id: '2', capture_status: 'complete', capture_error: null, fired_at: '2026-03-01T00:00:00Z',
      captured_at: '2026-03-01T00:01:00Z', has_material: true, lines: ['- 材料の状態: 集めました。'],
    })
    show([item('2', '完了', { capture_status: 'complete', evidence_saved: true })], '2', false)
    // 見出しに、どのスナップショットの材料かを添える（条件を変えて一覧が変わっても分かるように）
    const region = await screen.findByRole('region', { name: '発火時の材料（完了）' })
    expect(region).toHaveTextContent('材料の状態: 集めました。')
    expect(vi.mocked(apiGet).mock.calls[0][0]).toBe('/api/incident-timeline/snapshots/manual/2/evidence?time_zone=UTC')
  })

  it('一覧から選んだ区画は「閉じる」で閉じ、その行へフォーカスを戻す。一覧を畳んでいれば見出しへ', async () => {
    vi.mocked(apiGet).mockResolvedValue(evidence)
    const { unmount } = show([item('2', '完了', { capture_status: 'complete', evidence_saved: true })], '2')
    fireEvent.click(await screen.findByRole('button', { name: '閉じる' }))
    expect(screen.queryByRole('region', { name: /発火時の材料/ })).toBeNull()
    expect(screen.getByRole('button', { name: '完了' })).toHaveFocus()
    // 同じ行を押し直したら、また開く
    fireEvent.click(screen.getByRole('button', { name: '完了' }))
    expect(await screen.findByRole('region', { name: /発火時の材料/ })).toBeInTheDocument()
    unmount()
    const { openFromOutside } = show([item('2', '完了', { capture_status: 'complete', evidence_saved: true })], '2', false)
    fireEvent.click(await screen.findByRole('button', { name: '閉じる' }))
    expect(screen.getByRole('button', { name: /スナップショット/ })).toHaveFocus()
    // 閉じた後、インシデントなど外から同じスナップショットを開く頼みが来たら、また出す
    openFromOutside('2')
    expect(await screen.findByRole('region', { name: /発火時の材料/ })).toBeInTheDocument()
  })

  it('区画を閉じずに同じ行を押し直したら、材料を読み直す（収集が終わった後に、まだ集めていると出し続けない）', async () => {
    const partial = { ...evidence, capture_status: 'partial', lines: ['- 材料の状態: まだ集めています。'] }
    vi.mocked(apiGet).mockResolvedValue(partial)
    show([item('2', '途中', { capture_status: 'partial', evidence_saved: true })], '2')
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    expect(await within(region).findByText('材料の状態: まだ集めています。')).toBeInTheDocument()
    // 一覧の行は古いまま（partial）。サーバでは収集が終わった
    vi.mocked(apiGet).mockResolvedValue(evidence)
    fireEvent.click(screen.getByRole('button', { name: '途中' }))
    expect(await within(screen.getByRole('region', { name: /発火時の材料/ })).findByText('材料の状態: 集めました。')).toBeInTheDocument()
    expect(apiGet).toHaveBeenCalledTimes(2)
  })

  it('外から同じスナップショットを開き直したときも、材料を読み直す', async () => {
    vi.mocked(apiGet).mockResolvedValue(evidence)
    const { openFromOutside } = show([item('2', '完了', { capture_status: 'complete', evidence_saved: true })], '2', false)
    await screen.findByText('材料の状態: 集めました。')
    openFromOutside('2')
    await vi.waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2))
  })

  it('材料の行が無いと分かっている手動の行を選んでも読まない', () => {
    show([item('1', '手動', { snapshot_kind: 'manual', has_result: true })], '1')
    expect(apiGet).not.toHaveBeenCalled()
  })
})

describe('一覧の項目の材料の欄', () => {
  const raw = (extra: Record<string, unknown>) => ({
    snapshot_id: '1', from: '2026-03-01T00:00:00Z', to: '2026-03-01T01:00:00Z', operator_note: 'x',
    timestamp_utc: '2026-03-01T00:00:00Z', build_request_payload: { from: '2026-03-01T00:00:00Z', to: '2026-03-01T01:00:00Z' }, ...extra,
  })
  it('状態・理由・残っているか・紐付けられるかを読み、古いサーバと知らない値では一覧を壊さない', () => {
    expect(incidentTimelineManualSnapshotListItemSchema.parse(raw({
      capture_status: 'skipped', capture_error: '上限', evidence_saved: true, linkable: false,
    }))).toMatchObject({ capture_status: 'skipped', capture_error: '上限', evidence_saved: true, linkable: false })
    const old = incidentTimelineManualSnapshotListItemSchema.parse(raw({}))
    expect(old).toMatchObject({ evidence_saved: false })
    expect(old.linkable).toBeUndefined()
    expect(incidentTimelineManualSnapshotListItemSchema.parse(raw({ linkable: 'yes' })).linkable).toBeUndefined()
    expect(incidentTimelineManualSnapshotListItemSchema.parse(raw({ capture_status: 'weird' })).capture_status).toBeNull()
  })
})
