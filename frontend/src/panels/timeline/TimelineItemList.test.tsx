import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { timelineViewItemSchema, type TimelineViewItem } from '../../api/schemas'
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
