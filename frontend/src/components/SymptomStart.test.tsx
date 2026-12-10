/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { parseTimelineHash } from '../routing/timelineHash'
import { SymptomStartButton } from './SymptomStart'

const VC_A = '11111111-1111-4111-8111-11111111111a'
const VC_B = '11111111-1111-4111-8111-11111111111b'

function searchResponse(query: string) {
  return {
    query,
    entities: {
      items: [
        { vcenter_id: VC_A, vcenter_name: 'vc-a', moid: 'vm-42', entity_type: 'VirtualMachine', name: 'db-01', removed_at: null },
        { vcenter_id: VC_B, vcenter_name: 'vc-b', moid: 'vm-42', entity_type: 'VirtualMachine', name: 'db-01', removed_at: null },
        { vcenter_id: VC_A, vcenter_name: 'vc-a', moid: 'host-7', entity_type: 'HostSystem', name: 'db-host', removed_at: null },
        { vcenter_id: VC_A, vcenter_name: 'vc-a', moid: 'datastore-3', entity_type: 'Datastore', name: 'db-ds', removed_at: null },
      ],
      total: 4,
    },
    event_types: { items: [], total: 0 },
    incidents: { items: [], total: 0 },
  }
}

let queries: string[] = []
let failSearch = false

beforeEach(() => {
  queries = []
  failSearch = false
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/api/search') {
      const q = url.searchParams.get('q') ?? ''
      queries.push(q)
      if (failSearch) return new Response('boom', { status: 500 })
      return new Response(JSON.stringify(searchResponse(q)), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('not found', { status: 404 })
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function open(onNavigate = vi.fn()) {
  render(<SymptomStartButton onNavigate={onNavigate} />)
  fireEvent.click(screen.getByRole('button', { name: '症状から調査を始める' }))
  const dialog = screen.getByRole('dialog', { name: '症状から調査を始める' })
  return { dialog, onNavigate }
}

async function typeTarget(dialog: HTMLElement, text: string) {
  fireEvent.change(within(dialog).getByRole('searchbox', { name: /対象を探す/ }), { target: { value: text } })
  await waitFor(() => expect(queries).toContain(text))
}

describe('症状から調査を始める入口（Issue #554）', () => {
  it('6 つの症状を選択肢に並べる', () => {
    const { dialog } = open()
    const group = within(dialog).getByRole('radiogroup', { name: 'どんな症状ですか' })
    expect(within(group).getAllByRole('radio').map((radio) => radio.closest('label')?.textContent)).toEqual([
      'VM が遅い',
      'ホストが切断された、応答しない',
      'データストアにアクセスできない、容量が足りない',
      'vMotion や電源操作などのタスクが失敗する',
      'ネットワークがつながらない',
      '何が起きたか分からない（アラートだけ受け取った）',
    ])
  })

  it('症状を選ばずに開こうとすると、欄の下に理由を出して開かない', () => {
    const { dialog, onNavigate } = open()
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(within(dialog).getByText('症状を選んでください。')).toBeTruthy()
    expect(onNavigate).not.toHaveBeenCalled()
  })

  it('症状と対象を選ぶと、1 回の操作でその症状の条件のタイムラインを開く。候補は症状の対象の種類だけで、vCenter で見分けられる', async () => {
    const { dialog, onNavigate } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'VM が遅い' }))
    await typeTarget(dialog, 'db')
    const candidates = await within(dialog).findByRole('list', { name: '対象の候補' })
    // VM が遅いでは VM だけ。同じ名前・同じ moid の VM は vCenter の名前で見分ける
    expect(within(candidates).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'db-01（VM・vc-a）', 'db-01（VM・vc-b）',
    ])
    fireEvent.click(within(candidates).getByRole('button', { name: 'db-01（VM・vc-b）' }))
    expect(within(dialog).getByText('db-01（VM・vc-b）', { selector: 'strong' })).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(onNavigate).toHaveBeenCalledTimes(1)
    const parsed = parseTimelineHash(onNavigate.mock.calls[0][0] as string)!
    expect(parsed.symptom).toBe('vm-slow')
    expect(parsed.conditions).toMatchObject({
      vcenterId: VC_B, entity: 'db-01', entityMoid: 'vm-42',
      range: { mode: 'rolling', durationMs: 6 * 3_600_000 },
      sources: ['event', 'alert', 'metric'],
    })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('データストアの症状ではデータストアとホストを候補にする', async () => {
    const { dialog } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'データストアにアクセスできない、容量が足りない' }))
    await typeTarget(dialog, 'db')
    const candidates = await within(dialog).findByRole('list', { name: '対象の候補' })
    expect(within(candidates).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'db-host（ホスト・vc-a）', 'db-ds（データストア・vc-a）',
    ])
  })

  it('対象を選ばずに開くと、すべての vCenter・対象の指定なしで開く', () => {
    const { dialog, onNavigate } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'ネットワークがつながらない' }))
    expect(within(dialog).getByText(/対象を選ばずに開くと、すべての vCenter のすべての対象/)).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    const parsed = parseTimelineHash(onNavigate.mock.calls[0][0] as string)!
    expect(parsed.symptom).toBe('network')
    expect(parsed.conditions).toMatchObject({ vcenterId: '', entity: '', entityMoid: null })
  })

  it('「何が起きたか分からない」では対象の欄を出さない', () => {
    const { dialog } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: '何が起きたか分からない（アラートだけ受け取った）' }))
    expect(within(dialog).queryByRole('searchbox')).toBeNull()
    expect(within(dialog).getByText(/対象は選びません/)).toBeTruthy()
  })

  it('症状を替えて対象の種類が合わなくなったら、選んだ対象を外す', async () => {
    const { dialog, onNavigate } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'vMotion や電源操作などのタスクが失敗する' }))
    await typeTarget(dialog, 'db')
    const candidates = await within(dialog).findByRole('list', { name: '対象の候補' })
    fireEvent.click(within(candidates).getByRole('button', { name: 'db-01（VM・vc-a）' }))
    fireEvent.click(within(dialog).getByRole('radio', { name: 'ホストが切断された、応答しない' }))
    expect(within(dialog).queryByText('db-01（VM・vc-a）', { selector: 'strong' })).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(parseTimelineHash(onNavigate.mock.calls[0][0] as string)!.conditions.entityMoid).toBeNull()
  })

  it('検索に失敗したら理由と再試行を出す', async () => {
    failSearch = true
    const { dialog } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'VM が遅い' }))
    await typeTarget(dialog, 'db')
    expect(await within(dialog).findByText(/対象を検索できませんでした/)).toBeTruthy()
    failSearch = false
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: '対象の検索を再試行' }))
    })
    expect(await within(dialog).findByRole('list', { name: '対象の候補' })).toBeTruthy()
  })

  it('キャンセルで閉じ、開かない', () => {
    const { dialog, onNavigate } = open()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'VM が遅い' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(onNavigate).not.toHaveBeenCalled()
  })
})
