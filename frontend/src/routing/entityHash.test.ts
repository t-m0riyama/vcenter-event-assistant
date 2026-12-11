import { describe, expect, it } from 'vitest'

import { entityDetailHash, entityFromHash, entityKindOf } from './entityHash'

const VC = '11111111-1111-4111-8111-111111111111'

describe('entityDetailHash', () => {
  it('moid を encodeURIComponent で囲み、期間は渡したときだけ付ける', () => {
    expect(entityDetailHash({ vcenterId: VC, moid: 'host-10' })).toBe(`#/entity/${VC}/host-10`)
    expect(entityDetailHash({ vcenterId: VC, moid: 'vm 1/a?b#c', range: '6h' }))
      .toBe(`#/entity/${VC}/vm%201%2Fa%3Fb%23c?range=6h`)
  })

  it('作った URL を読むと、同じ対象と期間に戻る（往復）', () => {
    for (const moid of ['host-10', 'vm 1/a?b#c', 'dvportgroup-日本語', '%41']) {
      const parsed = entityFromHash(entityDetailHash({ vcenterId: VC, moid, range: '1h' }))
      expect(parsed).toEqual({ ok: true, vcenterId: VC, moid, range: '1h', rangeIssue: null })
    }
  })
})

describe('過去の検知のパターン（Issue #574 の PR C2）', () => {
  it('パターンを渡したときだけ付け、読むと同じパターンに戻る', () => {
    const hash = entityDetailHash({ vcenterId: VC, moid: 'host-1', range: '24h', pattern: 'host-conn-flapping' })
    expect(hash).toBe(`#/entity/${VC}/host-1?range=24h&pattern=host-conn-flapping`)
    expect(entityFromHash(hash)).toEqual({
      ok: true, vcenterId: VC, moid: 'host-1', range: '24h', rangeIssue: null, pattern: 'host-conn-flapping',
    })
    expect(entityDetailHash({ vcenterId: VC, moid: 'host-1', pattern: 'pdl' })).toBe(`#/entity/${VC}/host-1?pattern=pdl`)
    expect(entityFromHash(`#/entity/${VC}/host-1?pattern=pdl`)).toMatchObject({ range: '24h', pattern: 'pdl' })
  })

  it('パターンの形でない値は読まない（絞らずに開く）', () => {
    for (const raw of ['', 'a b', 'x'.repeat(65), '%E6%97%A5']) {
      const parsed = entityFromHash(`#/entity/${VC}/host-1?pattern=${raw}`)
      expect(parsed).toMatchObject({ ok: true })
      expect(parsed && parsed.ok && parsed.pattern).toBeFalsy()
    }
  })
})

describe('entityFromHash', () => {
  it('対象の詳細でない URL は null', () => {
    expect(entityFromHash('#/timeline')).toBeNull()
    expect(entityFromHash('#/entityx/a/b')).toBeNull()
    expect(entityFromHash('')).toBeNull()
  })

  it('range を省くと 24h で開き、問題は出さない', () => {
    expect(entityFromHash(`#/entity/${VC}/host-10`))
      .toEqual({ ok: true, vcenterId: VC, moid: 'host-10', range: '24h', rangeIssue: null })
  })

  it('知らない range は 24h で開き、理由を返す', () => {
    expect(entityFromHash(`#/entity/${VC}/host-10?range=7d`)).toEqual({
      ok: true,
      vcenterId: VC,
      moid: 'host-10',
      range: '24h',
      rangeIssue: '期間の指定（7d）は使えないため、直近 24 時間で表示しています。',
    })
  })

  it('vCenter の ID が UUID の形でない・moid が空・moid が 256 文字を超えると読めない', () => {
    const unreadable = (hash: string) => {
      const parsed = entityFromHash(hash)
      expect(parsed?.ok).toBe(false)
      return parsed && !parsed.ok ? parsed.reason : ''
    }
    expect(unreadable('#/entity')).toBe('vCenter の ID が UUID の形ではありません。')
    expect(unreadable('#/entity/not-a-uuid/host-10')).toBe('vCenter の ID が UUID の形ではありません。')
    expect(unreadable(`#/entity/${VC}`)).toBe('対象の moid がありません。')
    expect(unreadable(`#/entity/${VC}/`)).toBe('対象の moid がありません。')
    expect(unreadable(`#/entity/${VC}/${'x'.repeat(257)}`)).toBe('対象の moid が 256 文字を超えています。')
    expect(entityFromHash(`#/entity/${VC}/${'x'.repeat(256)}`)?.ok).toBe(true)
  })

  it('末尾の / は moid に入れない（手で書いた URL）。途中のエンコードしていない / は moid の一部のまま', () => {
    expect(entityFromHash(`#/entity/${VC}/host-10/`))
      .toEqual({ ok: true, vcenterId: VC, moid: 'host-10', range: '24h', rangeIssue: null })
    expect(entityFromHash(`#/entity/${VC}/host-10/?range=6h`)).toMatchObject({ ok: true, moid: 'host-10', range: '6h' })
    expect(entityFromHash(`#/entity/${VC}/a/b`)).toMatchObject({ ok: true, moid: 'a/b' })
    // エンコードした末尾の /（%2F）は moid の一部（作った URL の往復を保つ）
    expect(entityFromHash(`#/entity/${VC}/host-10%2F`)).toMatchObject({ ok: true, moid: 'host-10/' })
  })

  it('読めない % の並びは、そのままの文字を moid にする', () => {
    expect(entityFromHash(`#/entity/${VC}/vm-%E0`)).toMatchObject({ ok: true, moid: 'vm-%E0' })
  })
})

describe('entityKindOf', () => {
  it('1.1 の 7 つの種類の名前を 5 つの区分にし、範囲外は null', () => {
    expect(entityKindOf('VirtualMachine')).toBe('vm')
    expect(entityKindOf('HostSystem')).toBe('host')
    expect(entityKindOf('Datastore')).toBe('datastore')
    expect(entityKindOf('ClusterComputeResource')).toBe('cluster')
    expect(entityKindOf('Network')).toBe('network')
    expect(entityKindOf('DistributedVirtualPortgroup')).toBe('network')
    expect(entityKindOf('OpaqueNetwork')).toBe('network')
    for (const other of ['Folder', 'Datacenter', 'ResourcePool', 'VmwareDistributedVirtualSwitch', '', null, undefined]) {
      expect(entityKindOf(other)).toBeNull()
    }
  })
})
