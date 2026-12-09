import type { MainTabId, TabRowId } from '../components/main-tab-icons'
import type { SettingsSubTabId } from '../components/settings-subtab-icons'

export const MAIN_TAB_IDS: readonly MainTabId[] = [
  'summary',
  'timeline',
  'incidents',
  'events',
  'logs',
  'metrics',
  'alerts',
  'digests',
  'chat',
  'settings',
  'entity',
] as const

/**
 * タブの並びに出すタブ。対象の詳細（`entity`）は URL で開く画面で、並びには出さない（Issue #553 の計画書 2.2）。
 */
export const TAB_ROW_IDS: readonly TabRowId[] = MAIN_TAB_IDS.filter((id): id is TabRowId => id !== 'entity')

export const SETTINGS_SUB_TAB_IDS: readonly SettingsSubTabId[] = [
  'general',
  'vcenters',
  'score_rules',
  'event_type_guides',
  'alerts',
  'plugins',
  'diagnostics',
  'users',
  'directories',
  'chat_samples',
] as const

const MAIN_TAB_SET = new Set<string>(MAIN_TAB_IDS)
const SETTINGS_SUB_TAB_SET = new Set<string>(SETTINGS_SUB_TAB_IDS)

export type ParsedAppHash = {
  readonly tab: MainTabId
  readonly settingsSubTab: SettingsSubTabId
}

function isMainTabId(value: string): value is MainTabId {
  return MAIN_TAB_SET.has(value)
}

function isSettingsSubTabId(value: string): value is SettingsSubTabId {
  return SETTINGS_SUB_TAB_SET.has(value)
}

/**
 * `#/events` や `#/settings/score_rules` 形式のハッシュをタブ状態へ解釈する。
 * 無効・空のときは概要タブへフォールバックする。
 */
export function parseAppHash(hash: string): ParsedAppHash {
  const raw = hash.split('?', 1)[0].replace(/^#/, '').replace(/^\//, '')
  const segments = raw.split('/').filter(Boolean)

  if (segments.length === 0) {
    return { tab: 'summary', settingsSubTab: 'general' }
  }

  const first = segments[0]
  if (!isMainTabId(first)) {
    return { tab: 'summary', settingsSubTab: 'general' }
  }

  if (first === 'settings') {
    const sub = segments[1]
    if (sub && isSettingsSubTabId(sub)) {
      return { tab: 'settings', settingsSubTab: sub }
    }
    return { tab: 'settings', settingsSubTab: 'general' }
  }

  return { tab: first, settingsSubTab: 'general' }
}

/** 現在のタブ状態から共有・リロード可能なハッシュ文字列を組み立てる。 */
export function buildAppHash(tab: TabRowId, settingsSubTab: SettingsSubTabId = 'general'): string {
  if (tab === 'settings') {
    return `#/settings/${settingsSubTab}`
  }
  // 対象の詳細の URL（vCenter と moid）は詳細画面のパネルが持ち、ここでは作れない。型で弾いているが、
  // 型を外して呼ばれたら黙って別の画面へ移さず、例外にする
  if ((tab as MainTabId) === 'entity') {
    throw new Error('buildAppHash: the entity tab has no tab-only URL; use entityDetailHash')
  }
  return `#/${tab}`
}

/** ブラウザ URL のハッシュを更新する（履歴は replace）。 */
export function replaceAppHash(tab: TabRowId, settingsSubTab: SettingsSubTabId = 'general'): void {
  const nextHash = buildAppHash(tab, settingsSubTab)
  const { pathname, search, hash } = window.location
  if (hash === nextHash) {
    return
  }
  window.history.replaceState(null, '', `${pathname}${search}${nextHash}`)
}
