import { describe, expect, it } from 'vitest'

import { buildAppHash, MAIN_TAB_IDS, parseAppHash, TAB_ROW_IDS } from './appHashRouting'

describe('parseAppHash', () => {
  it('defaults to summary when hash is empty', () => {
    expect(parseAppHash('')).toEqual({ tab: 'summary', settingsSubTab: 'general' })
    expect(parseAppHash('#')).toEqual({ tab: 'summary', settingsSubTab: 'general' })
  })

  it('parses main tab paths', () => {
    expect(parseAppHash('#/events')).toEqual({ tab: 'events', settingsSubTab: 'general' })
    expect(parseAppHash('#/metrics')).toEqual({ tab: 'metrics', settingsSubTab: 'general' })
  })

  it('parses settings sub tab paths', () => {
    expect(parseAppHash('#/settings')).toEqual({ tab: 'settings', settingsSubTab: 'general' })
    expect(parseAppHash('#/settings/vcenters')).toEqual({
      tab: 'settings',
      settingsSubTab: 'vcenters',
    })
    expect(parseAppHash('#/settings/score_rules')).toEqual({
      tab: 'settings',
      settingsSubTab: 'score_rules',
    })
    expect(parseAppHash('#/settings/plugins')).toEqual({
      tab: 'settings',
      settingsSubTab: 'plugins',
    })
  })

  it('falls back for unknown paths', () => {
    expect(parseAppHash('#/unknown')).toEqual({ tab: 'summary', settingsSubTab: 'general' })
    expect(parseAppHash('#/settings/unknown')).toEqual({
      tab: 'settings',
      settingsSubTab: 'general',
    })
  })
})

describe('buildAppHash', () => {
  it('builds main and settings hashes', () => {
    expect(buildAppHash('events')).toBe('#/events')
    expect(buildAppHash('settings', 'alerts')).toBe('#/settings/alerts')
    expect(buildAppHash('settings', 'plugins')).toBe('#/settings/plugins')
  })

  it('対象の詳細の URL は作らない（パネルが持つ）', () => {
    // 詳細画面の URL（vCenter と moid）はここでは作れない。誤って呼べないよう型で弾き、呼ばれたら例外にする
    expect(() => buildAppHash('entity' as never)).toThrow(/entity/)
  })
})

describe('対象の詳細（並びに出さないタブ）', () => {
  it('#/entity/<vCenter>/<moid> を entity のタブにする（対象は返さない）', () => {
    expect(parseAppHash('#/entity/11111111-1111-4111-8111-111111111111/host-10?range=6h'))
      .toEqual({ tab: 'entity', settingsSubTab: 'general' })
    // 読めない URL も対象の詳細で開き、理由を出す（概要に戻さない）
    expect(parseAppHash('#/entity')).toEqual({ tab: 'entity', settingsSubTab: 'general' })
  })

  it('タブの並び（MAIN_TAB_IDS）には入るが、並びに出すタブには入らない', () => {
    expect(MAIN_TAB_IDS).toContain('entity')
    expect(TAB_ROW_IDS).not.toContain('entity')
    expect(TAB_ROW_IDS).toEqual(MAIN_TAB_IDS.filter((id) => id !== 'entity'))
  })
})
