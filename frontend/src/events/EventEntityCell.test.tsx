import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { entityDetailHash } from '../routing/entityHash'
import { EventEntityCell } from './EventEntityCell'
import { vcenterNameLookup } from './vcenterNameLookup'

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'

const event = {
  occurred_at: '2026-10-03T01:00:00Z',
  vcenter_id: VC,
  entity_name: 'esx01.example.local',
  entity_moid: 'host-10',
  entity_type: 'HostSystem',
}

function inRow(cell: React.ReactNode) {
  return render(
    <table>
      <tbody>
        <tr>{cell}</tr>
      </tbody>
    </table>,
  )
}

describe('EventEntityCell', () => {
  it('対象名を、その対象の詳細画面へのリンクにする（行の「タイムライン」は各画面に残す）', () => {
    inRow(<EventEntityCell event={event} />)
    const link = screen.getByRole('link', { name: 'esx01.example.local の詳細を開く' })
    expect(link).toHaveTextContent(/^esx01\.example\.local$/)
    expect(link.getAttribute('href')).toBe(entityDetailHash({ vcenterId: VC, moid: 'host-10' }))
    // 1 つの名前にリンクは 1 つだけ（タイムラインへのリンクを重ねない）
    expect(screen.getAllByRole('link')).toHaveLength(1)
  })

  it.each([
    'VirtualMachine', 'HostSystem', 'Datastore', 'ClusterComputeResource', 'Network', 'DistributedVirtualPortgroup', 'OpaqueNetwork',
  ])('%s の対象は詳細画面へのリンクにする', (entityType) => {
    inRow(<EventEntityCell event={{ ...event, entity_type: entityType, entity_moid: 'x-1' }} />)
    expect(screen.getByRole('link').getAttribute('href')).toBe(entityDetailHash({ vcenterId: VC, moid: 'x-1' }))
  })

  it.each([
    ['moid の無い行', { entity_moid: null }],
    ['種類の無い行', { entity_type: null }],
    ['フォルダ', { entity_type: 'Folder', entity_moid: 'group-d1' }],
    ['データセンター', { entity_type: 'Datacenter', entity_moid: 'datacenter-1' }],
    ['リソースプール', { entity_type: 'ResourcePool', entity_moid: 'resgroup-1' }],
  ])('%sは、名前を文字だけで出す（詳細画面へのリンクを出さない）', (_name, overrides) => {
    inRow(<EventEntityCell event={{ ...event, ...overrides }} />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByRole('cell')).toHaveTextContent(/^esx01\.example\.local$/)
    expect(screen.getByTitle('esx01.example.local')).toHaveClass('event-entity-cell__name')
  })

  it('前後に空白のある対象名は、空白を除いて出す', () => {
    inRow(<EventEntityCell event={{ ...event, entity_name: ' esx01 ' }} />)
    expect(screen.getByRole('link', { name: 'esx01 の詳細を開く' })).toHaveTextContent(/^esx01$/)
  })

  it('対象名は点の後で折り返し、2 段に抑えるクラスと全体を見せる title を付ける', () => {
    inRow(<EventEntityCell event={{ ...event, entity_name: 'esxi-prod-01.dc1.corp.example.co.jp' }} />)
    const link = screen.getByRole('link')
    expect(link.querySelectorAll('wbr')).toHaveLength(5)
    const name = link.closest('.event-entity-cell__name')!
    expect(name).not.toBeNull()
    expect(name).toHaveAttribute('title', 'esxi-prod-01.dc1.corp.example.co.jp')
  })

  it('対象の無いイベントは「—」で、リンクを置かない', () => {
    inRow(<EventEntityCell event={{ ...event, entity_name: null }} />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByRole('cell')).toHaveTextContent(/^—$/)
  })

  it('空白だけの対象名も「—」にする', () => {
    inRow(<EventEntityCell event={{ ...event, entity_name: '  ' }} />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByRole('cell')).toHaveTextContent(/^—$/)
  })

  it('vCenter 名を渡すと対象の下に添え、リンクの名前にも含める', () => {
    inRow(<EventEntityCell event={event} vcenterName="vc-tokyo" />)
    expect(screen.getByRole('link', { name: 'esx01.example.local（vCenter「vc-tokyo」）の詳細を開く' })).toBeInTheDocument()
    const name = screen.getByText('vc-tokyo')
    expect(name).toHaveClass('event-entity-cell__vcenter')
    expect(name).toHaveAttribute('title', 'vc-tokyo')
  })

  it('対象の無いイベントでも vCenter 名は添える', () => {
    inRow(<EventEntityCell event={{ ...event, entity_name: null }} vcenterName="vc-tokyo" />)
    expect(screen.getByRole('cell')).toHaveTextContent('—vc-tokyo')
  })
})

describe('vcenterNameLookup', () => {
  it('vCenter が 2 台以上のときだけ名前を引く', () => {
    const one = vcenterNameLookup([{ id: VC, name: 'vc-a' }])
    expect(one(VC)).toBeUndefined()
    const two = vcenterNameLookup([{ id: VC, name: 'vc-a' }, { id: VC2, name: 'vc-b' }])
    expect(two(VC)).toBe('vc-a')
    expect(two(VC2)).toBe('vc-b')
  })

  it('2 台以上で名前を引けない ID は、ほかの行と混ざらないよう「不明な vCenter」と ID の先頭を出す', () => {
    const two = vcenterNameLookup([{ id: VC, name: 'vc-a' }, { id: VC2, name: 'vc-b' }])
    expect(two('33333333-3333-4333-8333-333333333333')).toBe('不明な vCenter（33333333）')
  })
})
