import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { timelineViewItemSchema, type TimelineViewItem } from '../../api/schemas'
import { ExplainInChatContext } from '../../components/explainInChatContext'
import type { ChatHandoff } from '../../hooks/chatHandoff'
import { TimelineItemList } from './TimelineItemList'

vi.mock('../../auth/useAuth', () => ({ useAuth: () => ({ hasRole: () => true }) }))

const base: TimelineViewItem = {
  id: 'event:1',
  kind: 'event',
  timestamp_utc: '2026-03-22T00:50:00Z',
  title: 'VmMigratedEvent',
  level: 'warning',
  count: 1,
  entity_name: 'web-01',
  entity_type: 'VirtualMachine',
  vcenter_id: '9a56aa1d-aec6-47ed-9801-ba7ff31d944c',
  ref: { event_id: 1, event_type: 'VmMigratedEvent', entity_moid: 'vm-1' },
}

function renderList(items: TimelineViewItem[], expandedIds: ReadonlySet<string> = new Set()) {
  return render(
    <TimelineItemList
      items={items}
      timeZone="UTC"
      nearestAnchorId={null}
      expandedIds={expandedIds}
      highlightedIds={undefined}
      cluesByRow={new Map()}
      onGoToClue={() => {}}
      onToggle={() => {}}
      reveal={null}
      guideLoader={{ get: async () => null }}
      onFilterEntity={() => {}}
      onSetAnchor={() => {}}
    />,
  )
}

function rowButton(id: string): HTMLElement {
  const row = document.querySelector(`[data-item-id="${id}"]`) as HTMLElement
  return within(row).getAllByRole('button')[0]
}

describe('関連する対象として一致した行の印', () => {
  it('related の行にだけ「関連」を出し、スクリーンリーダーでも読める', () => {
    renderList([
      { ...base, id: 'event:1', entity_match: 'related' },
      { ...base, id: 'event:2', entity_name: 'esx-01', entity_match: 'primary' },
      { ...base, id: 'event:3', entity_name: 'esx-02' },
    ])
    const list = screen.getByRole('list', { name: '出来事の一覧' })
    expect(within(list).getAllByText('関連')).toHaveLength(1)
    expect(rowButton('event:1')).toHaveAccessibleName(/関連\s*（主な対象ではない）/)
    // 読み上げで「関連」を重ねない・title で同じ説明を繰り返さない
    expect(rowButton('event:1').textContent?.match(/関連/g)).toHaveLength(1)
    expect(within(rowButton('event:1')).getByText('関連').closest('[title]')).toBeNull()
    expect(rowButton('event:2')).not.toHaveAccessibleName(/関連/)
    expect(rowButton('event:3')).not.toHaveAccessibleName(/関連/)
  })

  it('開いた詳細に、絞り込んだ対象が主な対象ではないことを書く', () => {
    renderList([{ ...base, entity_match: 'related' }], new Set(['event:1']))
    const detail = screen.getByRole('region', { name: 'VmMigratedEvent の詳細' })
    expect(within(detail).getByText('絞り込んだ対象')).toBeInTheDocument()
    expect(within(detail).getByText(/このイベントの主な対象ではありません/)).toBeInTheDocument()
  })

  it('保存済みの古い結果（キーが無い行）も読め、印を出さない', () => {
    const raw = {
      id: 'event:9', kind: 'event', timestamp_utc: '2026-03-22T00:50:00Z', title: 'Old', level: 'info',
    }
    const parsed = timelineViewItemSchema.parse(raw)
    expect(parsed.entity_match).toBeUndefined()
    expect(timelineViewItemSchema.parse({ ...raw, entity_match: null }).entity_match).toBeNull()
    expect(timelineViewItemSchema.parse({ ...raw, entity_match: 'related' }).entity_match).toBe('related')
    renderList([parsed])
    expect(screen.queryByText('関連')).toBeNull()
  })
})

describe('この出来事を説明させる（Issue #557）', () => {
  const BUTTON = { name: /をチャットで説明させる$/ }
  const renderWithChat = (open: ((h: ChatHandoff) => void) | null, items: TimelineViewItem[], showingSaved = false) =>
    render(
      <ExplainInChatContext.Provider value={open}>
        <TimelineItemList
          items={items}
          timeZone="UTC"
          nearestAnchorId={null}
          expandedIds={new Set(items.map((i) => i.id))}
          highlightedIds={undefined}
          cluesByRow={new Map()}
          onGoToClue={() => {}}
          onToggle={() => {}}
          reveal={null}
          guideLoader={{ get: async () => null }}
          onFilterEntity={() => {}}
          onSetAnchor={() => {}}
          showingSaved={showingSaved}
        />
      </ExplainInChatContext.Provider>,
    )

  it('開いた行の操作にあり、イベント種別・対象・まとめた期間の前後 30 分でチャットを開く。メッセージは入れない', () => {
    const open = vi.fn()
    renderWithChat(open, [{
      ...base, title: 'タイトル', detail: '本文のメッセージ', count: 3, end_utc: '2026-03-22T01:10:00Z',
    }])
    const detail = screen.getByRole('region', { name: 'タイトル の詳細' })
    const button = within(detail).getByRole('button', { name: /^VmMigratedEvent・web-01（.+）をチャットで説明させる$/ })
    expect(button).toHaveTextContent('この出来事を説明させる')
    fireEvent.click(button)
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff).toMatchObject({
      from: '2026-03-22T00:20:00.000Z', to: '2026-03-22T01:40:00.000Z', vcenterId: base.vcenter_id, origin: 'explain',
    })
    expect(handoff.draft).toContain('- 種類: イベント')
    expect(handoff.draft).toContain('- 種別: VmMigratedEvent')
    expect(handoff.draft).toContain('- 対象: web-01')
    expect(handoff.draft).not.toContain('本文のメッセージ')
  })

  it('イベント以外の行は、行の見出しを種別にする', () => {
    const open = vi.fn()
    renderWithChat(open, [{ ...base, id: 'alert:1', kind: 'alert', title: 'ホストの接続断', ref: { alert_rule_name: 'ホストの接続断' } }])
    fireEvent.click(screen.getByRole('button', BUTTON))
    expect((open.mock.calls[0][0] as ChatHandoff).draft).toContain('- 種類: アラート\n- 種別: ホストの接続断')
  })

  it('名前の代わりに moid が入った行は、対象を下書きにも匿名化の登録にも入れない', () => {
    const open = vi.fn()
    renderWithChat(open, [{
      ...base, id: 'metric:1', kind: 'metric', title: 'CPU 使用率が 90% 超', entity_name: 'host-42',
      ref: { metric_key: 'host.cpu.usage_pct', entity_moid: 'host-42' },
    }])
    fireEvent.click(screen.getByRole('button', BUTTON))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff.draft).not.toContain('host-42')
    expect(handoff.entityName).toBeUndefined()
  })

  it('保存結果の表示中は、そのことをチャットに渡す', () => {
    const open = vi.fn()
    renderWithChat(open, [base], true)
    fireEvent.click(screen.getByRole('button', BUTTON))
    expect((open.mock.calls[0][0] as ChatHandoff).fromSavedSnapshot).toBe(true)
  })

  it('チャットを使えない利用者には出さない', () => {
    renderWithChat(null, [base])
    expect(screen.getByRole('button', { name: 'ここを起点にする' })).toBeInTheDocument()
    expect(screen.queryByRole('button', BUTTON)).toBeNull()
  })
})
