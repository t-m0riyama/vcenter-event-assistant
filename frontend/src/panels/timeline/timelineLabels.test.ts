import { describe, expect, it } from 'vitest'

import type { TimelineViewItem } from '../../api/schemas'
import { itemLogHost, itemLogKind, itemTitleBesideEntity, itemTitleIncludesEntity } from './timelineLabels'

type Item = Pick<TimelineViewItem, 'kind' | 'title' | 'entity_name' | 'ref'>

const HOST = 'esx01.example.com'
const log = (overrides: Partial<Item> = {}): Item => ({
  kind: 'log', title: `${HOST} vmkernel`, entity_name: HOST, ref: { log_id: 1, log_host: HOST, log_kind: 'vmkernel' }, ...overrides,
})

describe('ログの行のホストの表記と種類（Issue #569）', () => {
  it.each([
    ['項目のある行', log()],
    ['項目のキーが無い保存済みの行', log({ ref: { log_id: 1 } })],
    ['項目が null の保存済みの行', log({ ref: { log_id: 1, log_host: null, log_kind: null } })],
  ])('対象名と表記が同じなら、題は種類だけにする: %s', (_, item) => {
    expect(itemLogHost(item)).toBe(HOST)
    expect(itemLogKind(item)).toBe('vmkernel')
    expect(itemTitleIncludesEntity(item)).toBe(true)
    expect(itemTitleBesideEntity(item)).toBe('vmkernel')
  })

  it.each([
    ['IP で集めたホスト', '10.0.0.5', 'esx01'],
    ['対象名が表記の先頭と同じ', HOST, 'esx01'],
    ['表記が対象名の先頭と同じ', 'esx01', HOST],
  ])('対象名と表記が違えば「種類（表記）」にする: %s', (_, host, name) => {
    const item = log({ title: `${host} vmkernel`, entity_name: name, ref: { log_host: host, log_kind: 'vmkernel' } })
    expect(itemLogHost(item)).toBe(host)
    expect(itemLogKind(item)).toBe('vmkernel')
    expect(itemTitleIncludesEntity(item)).toBe(false)
    expect(itemTitleBesideEntity(item)).toBe(`vmkernel（${host}）`)
  })

  it('対象名の無い行は、題をそのまま出す', () => {
    expect(itemTitleBesideEntity(log({ entity_name: null }))).toBe(`${HOST} vmkernel`)
  })

  it('ログでない行は、今と同じく題の先頭の対象名だけを除く', () => {
    const event: Item = { kind: 'event', title: 'esx01 の切断', entity_name: 'esx01', ref: { event_type: 'X' } }
    expect(itemLogHost(event)).toBeNull()
    expect(itemLogKind(event)).toBeNull()
    expect(itemTitleIncludesEntity(event)).toBe(true)
    expect(itemTitleBesideEntity(event)).toBe('の切断')
    expect(itemTitleBesideEntity({ ...event, title: 'VmMigratedEvent' })).toBe('VmMigratedEvent')
  })
})
