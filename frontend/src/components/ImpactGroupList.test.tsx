import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { InventoryImpactResponse } from '../api/schemas'
import { ImpactGroupList, INLINE_ITEM_LIMIT } from './ImpactGroupList'

const impact = (overrides: Partial<InventoryImpactResponse> = {}): InventoryImpactResponse => ({
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' },
  at: '2026-12-09T05:59:00Z',
  status: 'ok',
  recorded_since: '2026-12-01T00:00:00Z',
  last_success_at: '2026-12-09T05:59:00Z',
  observed_before: '2026-12-09T05:00:00Z',
  observed_after: '2026-12-09T05:30:00Z',
  groups: [{ relation: 'cluster', items: [{ moid: 'domain-c1', entity_type: 'ClusterComputeResource', name: 'cl01', removed: false }], total: 1 }],
  changes: null,
  ...overrides,
}) as InventoryImpactResponse
const renderItem = (item: { name: string }) => <span>{item.name}</span>

describe('ImpactGroupList', () => {
  it('collapses a group past the exported inline limit', () => {
    const items = Array.from({ length: INLINE_ITEM_LIMIT + 1 }, (_, i) => ({
      moid: `vm-${i}`, entity_type: 'VirtualMachine', name: `vm${i}`, removed: false,
    }))
    const { container } = render(
      <ImpactGroupList
        impact={impact({ groups: [{ relation: 'vms', items, total: items.length }] } as Partial<InventoryImpactResponse>)}
        timeZone="UTC"
        renderItem={renderItem}
      />,
    )
    expect(INLINE_ITEM_LIMIT).toBe(5)
    expect(container.querySelector('details.impact-groups__group')).not.toBeNull()
  })

  it('draws the extra groups last inside the same grid', () => {
    const { container } = render(
      <ImpactGroupList impact={impact()} timeZone="UTC" renderItem={renderItem} extraGroups={<div data-testid="lun">LUN（2 件）</div>} />,
    )
    const grid = container.querySelector('.impact-groups')!
    expect(grid.lastElementChild).toBe(screen.getByTestId('lun'))
    expect(within(grid as HTMLElement).getByRole('heading', { name: 'クラスタ（1 件）' })).toBeInTheDocument()
  })

  it('shows the grid when only the extra groups exist, and nothing when neither exists', () => {
    const { container, rerender } = render(
      <ImpactGroupList impact={impact({ groups: [] })} timeZone="UTC" renderItem={renderItem} extraGroups={<div data-testid="lun">LUN</div>} />,
    )
    expect(container.querySelector('.impact-groups')).toContainElement(screen.getByTestId('lun'))
    rerender(<ImpactGroupList impact={impact({ groups: [] })} timeZone="UTC" renderItem={renderItem} extraGroups={null} />)
    expect(container.querySelector('.impact-groups')).toBeNull()
  })

  it('uses the message the caller gives for a status, and the default for the others', () => {
    const { rerender } = render(
      <ImpactGroupList
        impact={impact({ status: 'stale' })}
        timeZone="UTC"
        renderItem={renderItem}
        statusMessages={{ stale: () => '記録が古いです。' }}
      />,
    )
    expect(screen.getByRole('note')).toHaveTextContent('記録が古いです。')
    rerender(
      <ImpactGroupList
        impact={impact({ status: 'unknown_target', groups: [] })}
        timeZone="UTC"
        renderItem={renderItem}
        statusMessages={{ stale: () => '記録が古いです。' }}
      />,
    )
    expect(screen.getByRole('note')).toHaveTextContent('この対象の関係の記録がありません。')
  })
})
