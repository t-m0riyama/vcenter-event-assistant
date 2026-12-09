import { useCallback, useEffect, useState } from 'react'

import type { MainTabId, TabRowId } from '../components/main-tab-icons'
import type { SettingsSubTabId } from '../components/settings-subtab-icons'
import { buildAppHash, parseAppHash, replaceAppHash } from '../routing/appHashRouting'

/**
 * メインタブと設定サブタブを URL ハッシュ（`#/events` 等）と双方向同期する。
 */
export function useAppTabHashSync() {
  const [tab, setTabState] = useState<MainTabId>(() => parseAppHash(window.location.hash).tab)
  const [settingsSubTab, setSettingsSubTabState] = useState<SettingsSubTabId>(
    () => parseAppHash(window.location.hash).settingsSubTab,
  )

  useEffect(() => {
    // 空のハッシュは詳細画面にならない（parseAppHash は概要を返す）
    if (!window.location.hash && tab !== 'entity') {
      replaceAppHash(tab, settingsSubTab)
    }
    // 初回のみ空ハッシュを正規化する
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const syncFromHash = () => {
      const parsed = parseAppHash(window.location.hash)
      setTabState(parsed.tab)
      setSettingsSubTabState(parsed.settingsSubTab)
    }
    window.addEventListener('hashchange', syncFromHash)
    return () => window.removeEventListener('hashchange', syncFromHash)
  }, [])

  const setTab = useCallback((next: TabRowId) => {
    if (parseAppHash(window.location.hash).tab === 'entity') {
      // 対象の詳細からタブへ移るときは履歴に積む（ブラウザの戻るで詳細画面に帰れるように。Issue #553 の計画書 2.3）
      window.location.hash = buildAppHash(next, settingsSubTab)
    } else {
      replaceAppHash(next, settingsSubTab)
    }
    setTabState(next)
  }, [settingsSubTab])

  const setSettingsSubTab = useCallback((next: SettingsSubTabId) => {
    setSettingsSubTabState(next)
    replaceAppHash('settings', next)
  }, [])

  return { tab, setTab, settingsSubTab, setSettingsSubTab }
}
