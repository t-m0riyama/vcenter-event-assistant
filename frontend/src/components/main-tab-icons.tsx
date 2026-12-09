import type { ReactElement } from 'react'

import { TabButtonSvgIcon } from './tab-svg-icon'

/**
 * アプリ上部メインタブ（概要〜設定）の識別子。タブ用インライン SVG と `App` のタブ状態で共有する。
 */
export type MainTabId =
  | 'summary'
  | 'events'
  | 'logs'
  | 'metrics'
  | 'digests'
  | 'alerts'
  | 'chat'
  | 'timeline'
  | 'incidents'
  | 'settings'
  /** 対象の詳細（Issue #553）。タブの並びには出さない（URL `#/entity/...` で開く）。 */
  | 'entity'

/**
 * タブの並びに出すタブ（`entity` を除く）。タブの切り替えと `buildAppHash` はこの型だけを受け取る。
 * 詳細画面の URL は vCenter と moid を要るので、タブの切り替えでは開けない（Issue #553）。
 */
export type TabRowId = Exclude<MainTabId, 'entity'>

/**
 * メインタブ用の装飾アイコン（`currentColor` でテーマに追従。スクリーンリーダーからは隠す）。
 */
export function MainTabIcon({ tabId }: { readonly tabId: MainTabId }): ReactElement {
  switch (tabId) {
    case 'summary':
      return (
        <TabButtonSvgIcon>
          <rect x="2" y="2" width="12" height="3" rx="0.75" />
          <rect x="2" y="7" width="5" height="7" rx="0.75" />
          <rect x="9" y="7" width="5" height="7" rx="0.75" />
        </TabButtonSvgIcon>
      )
    case 'logs':
    case 'events':
      return (
        <TabButtonSvgIcon>
          <circle cx="3.5" cy="4" r="1" />
          <circle cx="3.5" cy="8" r="1" />
          <circle cx="3.5" cy="12" r="1" />
          <line x1="6.5" y1="4" x2="13" y2="4" />
          <line x1="6.5" y1="8" x2="13" y2="8" />
          <line x1="6.5" y1="12" x2="13" y2="12" />
        </TabButtonSvgIcon>
      )
    case 'metrics':
      return (
        <TabButtonSvgIcon>
          <polyline points="2,12 5.5,8 9,10 14,4" />
        </TabButtonSvgIcon>
      )
    case 'digests':
      return (
        <TabButtonSvgIcon>
          <rect x="3" y="2" width="10" height="12" rx="1.25" />
          <line x1="5.5" y1="5.5" x2="10.5" y2="5.5" />
          <line x1="5.5" y1="8" x2="10.5" y2="8" />
          <line x1="5.5" y1="10.5" x2="9" y2="10.5" />
        </TabButtonSvgIcon>
      )
    case 'alerts':
      return (
        <TabButtonSvgIcon>
          <path d="M8 2a3 3 0 0 0-3 3v3.5c0 .3-.1.6-.3.8L3.5 11h9l-1.2-1.7c-.2-.2-.3-.5-.3-.8V5a3 3 0 0 0-3-3z" />
          <path d="M6 12a2 2 0 0 0 4 0H6z" />
        </TabButtonSvgIcon>
      )
    case 'chat':
      return (
        <TabButtonSvgIcon>
          <path d="M3.5 3.5h9a1.5 1.5 0 0 1 1.5 1.5v4.5a1.5 1.5 0 0 1-1.5 1.5H9.2L6.5 14v-2.5H3.5A1.5 1.5 0 0 1 2 9.5V5A1.5 1.5 0 0 1 3.5 3.5z" />
        </TabButtonSvgIcon>
      )
    case 'timeline':
      return (
        <TabButtonSvgIcon>
          <line x1="3" y1="8" x2="13" y2="8" />
          <circle cx="4.5" cy="8" r="1.25" />
          <circle cx="8" cy="8" r="1.25" />
          <circle cx="11.5" cy="8" r="1.25" />
        </TabButtonSvgIcon>
      )
    case 'entity':
      // タブの並びには出さないが、型のために割り当てる（対象を表す箱）
      return (
        <TabButtonSvgIcon>
          <rect x="3" y="3" width="10" height="10" rx="1.25" />
          <path d="M6 7h4M6 10h4" />
        </TabButtonSvgIcon>
      )
    case 'incidents':
      return (
        <TabButtonSvgIcon>
          <rect x="3" y="3" width="10" height="11" rx="1.25" />
          <path d="M6 3V2h4v1M8 6v3M8 11h.01" />
        </TabButtonSvgIcon>
      )
    case 'settings':
      /* 外周が凹凸する 6 歯の歯車輪郭（計画の「円周に短い歯」）＋中心穴 */
      return (
        <TabButtonSvgIcon>
          <path d="M8 2.2 10.1 4.4 13 5.1 12.2 8 13 10.9 10.1 11.6 8 13.8 5.9 11.6 3 10.9 3.8 8 3 5.1 5.9 4.4z" />
          <circle cx="8" cy="8" r="2.25" />
        </TabButtonSvgIcon>
      )
    default: {
      const _exhaustive: never = tabId
      return _exhaustive
    }
  }
}
