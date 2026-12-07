import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { timelineEntryHash } from '../routing/timelineHash'
import { EventEntityCell } from './EventEntityCell'
import { vcenterNameLookup } from './vcenterNameLookup'

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'

const event = {
  occurred_at: '2026-10-03T01:00:00Z',
  vcenter_id: VC,
  entity_name: 'esx01.example.local',
  entity_moid: 'host-10',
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

function params(link: HTMLElement) {
  return new URLSearchParams(link.getAttribute('href')!.split('?')[1])
}

describe('EventEntityCell', () => {
  it('対象名を、その vCenter と対象（moid）で絞ったタイムラインへのリンクにする', () => {
    inRow(<EventEntityCell event={event} />)
    const link = screen.getByRole('link', { name: '対象「esx01.example.local」で絞ったタイムラインを開く' })
    expect(link).toHaveTextContent(/^esx01\.example\.local$/)
    const p = params(link)
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity')).toBe('esx01.example.local')
    expect(p.get('entity_moid')).toBe('host-10')
    // 行の「タイムライン」リンクと同じ部品・同じ組み立て（起点の前後 30 分）で開く
    expect(link.getAttribute('href')).toBe(
      timelineEntryHash({ at: event.occurred_at, vcenterId: VC, entity: event.entity_name, entityMoid: 'host-10' }),
    )
  })

  it('対象名は点の後で折り返せるようにし、文字は変えない', () => {
    inRow(<EventEntityCell event={event} />)
    const link = screen.getByRole('link')
    expect(link.querySelectorAll('wbr')).toHaveLength(2)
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
    const link = screen.getByRole('link', { name: '対象「esx01.example.local」（vCenter「vc-tokyo」）で絞ったタイムラインを開く' })
    expect(link).toBeInTheDocument()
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
    expect(two('unknown')).toBeUndefined()
  })
})
