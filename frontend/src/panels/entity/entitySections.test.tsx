/**
 * @vitest-environment happy-dom
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { EntitySectionList } from './EntitySectionList'
import {
  ENTITY_SECTIONS,
  historySection,
  inventorySection,
  sectionsFor,
  type EntitySection,
  type EntitySectionProps,
} from './entitySections'

const VC = '11111111-1111-4111-8111-111111111111'

const SECTIONS: EntitySection[] = [
  { id: 'alarms', title: '現在のアラームと発火中のアラート', appliesTo: historySection, render: ({ moid }) => <p>アラーム {moid}</p> },
  { id: 'metrics', title: '主なメトリクス', appliesTo: inventorySection('vm', 'host', 'datastore'), render: ({ range }) => <p>メトリクス {range}</p> },
  { id: 'config', title: '構成の差分', appliesTo: ({ kind }) => kind === 'vm' || kind === 'host' || kind === 'cluster', render: () => <p>構成</p> },
]

const PROPS: Omit<EntitySectionProps, 'kind' | 'inInventory'> = {
  vcenterId: VC,
  moid: 'domain-c7',
  range: '6h',
  active: true,
}

describe('entitySections', () => {
  it('アラームとアラートの区画は、種類が分からなくても、構成の記録に無くても出す（PR C）', () => {
    const ids = (kind: EntitySectionProps['kind'], inInventory: boolean) => sectionsFor({ kind, inInventory }).map((s) => s.id)
    for (const kind of ['vm', 'host', 'datastore', 'cluster', 'network', null] as const) {
      expect(ids(kind, true)).toContain('alarms')
      expect(ids(kind, false)).toContain('alarms')
    }
    expect(ENTITY_SECTIONS.find((s) => s.id === 'alarms')?.title).toBe('アラームとアラート')
  })

  it('イベントと構成の差分の区画も、種類と構成の記録によらず出す（PR D。構成の差分は区画の中で種類を見る）', () => {
    for (const kind of ['vm', 'host', 'datastore', 'cluster', 'network', null] as const) {
      expect(sectionsFor({ kind, inInventory: false }).map((s) => s.id)).toEqual(['alarms', 'events', 'detections', 'incidents'])
    }
    expect(ENTITY_SECTIONS.find((s) => s.id === 'events')?.title).toBe('直近のイベントと構成の差分')
  })

  it('主なメトリクスの区画は、構成の記録にあるホスト・VM・データストアだけに出す（PR E、計画書 4.0）', () => {
    const ids = (kind: EntitySectionProps['kind'], inInventory: boolean) => sectionsFor({ kind, inInventory }).map((s) => s.id)
    for (const kind of ['host', 'vm', 'datastore'] as const) {
      expect(ids(kind, true)).toEqual(['alarms', 'events', 'detections', 'metrics', 'relations', 'incidents', 'states'])
      expect(ids(kind, false)).toEqual(['alarms', 'events', 'detections', 'incidents'])
    }
    for (const kind of ['cluster', 'network'] as const) expect(ids(kind, true)).toEqual(['alarms', 'events', 'detections', 'relations', 'incidents'])
    expect(ids(null, true)).toEqual(['alarms', 'events', 'detections', 'incidents'])
    expect(ENTITY_SECTIONS.find((s) => s.id === 'metrics')?.title).toBe('主なメトリクス')
  })

  it('関係する対象は構成の記録にある 5 つの種類に、過去のインシデントは種類と記録によらず出す（PR F、計画書 4.1）', () => {
    const ids = (kind: EntitySectionProps['kind'], inInventory: boolean) => sectionsFor({ kind, inInventory }).map((s) => s.id)
    for (const kind of ['host', 'vm', 'datastore', 'cluster', 'network'] as const) {
      expect(ids(kind, true)).toContain('relations')
      // 影響範囲は構成の記録に無い対象（unknown_target・not_recorded）では空を返すので出さない
      expect(ids(kind, false)).not.toContain('relations')
      expect(ids(kind, false)).toContain('incidents')
    }
    expect(ids(null, true)).not.toContain('relations')
    expect(ids(null, false)).toContain('incidents')
    expect(ENTITY_SECTIONS.find((s) => s.id === 'relations')?.title).toBe('関係する対象')
    expect(ENTITY_SECTIONS.find((s) => s.id === 'incidents')?.title).toBe('紐付いている過去のインシデント（解決済みを含む）')
  })

  it('現在の状態の区画は、構成の記録にあるホスト・VM・データストアだけに、最後に出す（PR G、計画書 4・4.0）', () => {
    const ids = (kind: EntitySectionProps['kind'], inInventory: boolean) => sectionsFor({ kind, inInventory }).map((s) => s.id)
    for (const kind of ['host', 'vm', 'datastore'] as const) {
      expect(ids(kind, true).at(-1)).toBe('states')
      expect(ids(kind, false)).not.toContain('states')
    }
    for (const kind of ['cluster', 'network'] as const) expect(ids(kind, true)).not.toContain('states')
    expect(ids(null, true)).not.toContain('states')
    expect(ENTITY_SECTIONS.find((s) => s.id === 'states')?.title).toBe('現在の状態')
  })

  it('種類の区分で出す区画を選ぶ。種類が分からなければ履歴の区画だけ', () => {
    const ids = (kind: EntitySectionProps['kind']) => sectionsFor({ kind, inInventory: true }, SECTIONS).map((s) => s.id)
    expect(ids('cluster')).toEqual(['alarms', 'config'])
    expect(ids('datastore')).toEqual(['alarms', 'metrics'])
    expect(ids('network')).toEqual(['alarms'])
    expect(sectionsFor({ kind: null, inInventory: false }, SECTIONS).map((s) => s.id)).toEqual(['alarms'])
  })

  it('構成の記録に無い対象（not_recorded・unknown_target）は、種類が分かっても構成の記録で決まる区画を出さない', () => {
    expect(sectionsFor({ kind: 'host', inInventory: false }, SECTIONS).map((s) => s.id)).toEqual(['alarms', 'config'])
    expect(inventorySection('host')({ kind: 'host', inInventory: false })).toBe(false)
    expect(inventorySection('host')({ kind: 'host', inInventory: true })).toBe(true)
    expect(inventorySection('host')({ kind: 'vm', inInventory: true })).toBe(false)
    expect(historySection({ kind: null, inInventory: false })).toBe(true)
  })

  it('区画ごとに見出しつきの region を描き、対象と期間を渡す', () => {
    render(<EntitySectionList sections={SECTIONS} {...PROPS} kind="cluster" inInventory />)
    const alarms = screen.getByRole('region', { name: '現在のアラームと発火中のアラート' })
    expect(within(alarms).getByRole('heading', { level: 3 })).toHaveTextContent('現在のアラームと発火中のアラート')
    expect(alarms).toHaveTextContent('アラーム domain-c7')
    expect(screen.getByRole('region', { name: '構成の差分' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '主なメトリクス' })).not.toBeInTheDocument()
  })

  it('出す区画が無ければ何も描かない', () => {
    const { container } = render(<EntitySectionList sections={[]} {...PROPS} kind="host" inInventory />)
    expect(container).toBeEmptyDOMElement()
  })
})
