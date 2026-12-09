import type { MainTabId } from './main-tab-icons'

/** メインタブのパネルの包みに付ける属性（`data-main-tab-panel="<タブ>"`）。 */
export const MAIN_TAB_PANEL_ATTRIBUTE = 'data-main-tab-panel'

function shown(element: Element): boolean {
  return element.closest('[hidden], dialog, [role="dialog"]') === null
}

/**
 * タブのパネルの最初の見出し（h2）へフォーカスを移す。見出しが無ければ false。
 * 見出しはフォーカスできるよう `tabIndex=-1` にする（Tab の順には入れない）。
 */
export function focusPanelHeading(tab: MainTabId, root: ParentNode = document): boolean {
  const panel = root.querySelector(`[${MAIN_TAB_PANEL_ATTRIBUTE}="${tab}"]`)
  if (panel === null || !shown(panel)) return false
  const heading = [...panel.querySelectorAll<HTMLElement>('h2')].find(shown)
  if (heading === undefined) return false
  if (!heading.hasAttribute('tabindex')) heading.tabIndex = -1
  heading.focus()
  return true
}

/** メインタブの並びの、選んでいるタブのボタン（並びから溢れていれば「タブを切り替え」）へフォーカスを移す。 */
export function focusActiveTabButton(root: ParentNode = document): boolean {
  const button = root.querySelector<HTMLElement>('nav.tabs .tabs__track button[aria-current="page"]:not([data-overflowed])')
    ?? root.querySelector<HTMLElement>('nav.tabs .tabs__trigger')
  if (button === null) return false
  button.focus()
  return true
}
