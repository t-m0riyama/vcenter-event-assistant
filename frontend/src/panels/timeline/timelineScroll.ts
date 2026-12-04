type Alignment = 'start' | 'center'

function keepColumnBelowHeader(column: HTMLElement, headerBottom: number) {
  const overlap = headerBottom + 1 - column.getBoundingClientRect().top
  if (overlap > 0) window.scrollBy(0, -Math.ceil(overlap))
}

function visibleColumnBounds(column: HTMLElement, headerBottom: number) {
  const bounds = column.getBoundingClientRect()
  return {
    top: Math.max(headerBottom, bounds.top + column.clientTop),
    bottom: Math.min(window.innerHeight, bounds.bottom),
  }
}

/** 直前まで見えていた段の見出しを、固定帯の高さが変わったあとも見える位置に保つ。 */
export function keepTimelineHeadingVisible(heading: HTMLElement | null, header: HTMLElement, previousHeight: number) {
  if (!heading?.isConnected) return
  const column = heading.closest<HTMLElement>('.timeline-workbench__column')
  if (!column) return
  const headerRect = header.getBoundingClientRect()
  const headingRect = heading.getBoundingClientRect()
  const columnRect = column.getBoundingClientRect()
  const visibleTop = Math.max(headerRect.top + previousHeight, columnRect.top)
  const visibleBottom = Math.min(window.innerHeight, columnRect.bottom)
  if (headingRect.bottom <= visibleTop || headingRect.top >= visibleBottom) return

  keepColumnBelowHeader(column, headerRect.bottom)
  const band = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
  if (!band) return
  const bandRect = band.getBoundingClientRect()
  const visible = visibleColumnBounds(column, headerRect.bottom)
  if (bandRect.top >= visible.top && bandRect.bottom <= visible.bottom) return

  // 見出しが見えていても、その下の帯が画面の下に押し出されることがある。
  // 段に移ったときと同じく、見出しの行を列内で合わせ、列の上端をページ側で合わせる。
  scrollTimelineTarget(heading.closest<HTMLElement>('.timeline-items__head') ?? heading, 'start')
  const alignedHeaderBottom = header.getBoundingClientRect().bottom
  const aligned = visibleColumnBounds(column, alignedHeaderBottom)
  const overflow = band.getBoundingClientRect().bottom - aligned.bottom
  const headingRoom = heading.getBoundingClientRect().top - aligned.top
  // 列内でも、見出しを残せる範囲で帯の下端を出す。
  if (overflow > 0 && headingRoom >= 1) {
    column.scrollTop += Math.min(Math.ceil(overflow), Math.floor(headingRoom))
  }
}

/** 列の上端と固定の見出しの下端の差がこの範囲なら、列は見出しのすぐ下に接している。 */
// 下限はページの拡大率による丸めのずれを見込む。
const ATTACHED_COLUMN_GAP = { min: -2, max: 4 }

export type TimelineColumnAnchor = { column: HTMLElement; gap: number }

/** 段の見出しを含む作業台の列について、列の上端と固定の見出しの下端の差を測る。 */
export function measureTimelineColumn(heading: HTMLElement | null, header: HTMLElement): TimelineColumnAnchor | null {
  const column = heading?.isConnected ? heading.closest<HTMLElement>('.timeline-workbench__column') : null
  if (!column) return null
  return { column, gap: column.getBoundingClientRect().top - header.getBoundingClientRect().bottom }
}

/**
 * 固定の見出しのすぐ下に接していた列が、描き直しで動いた分だけページを戻す。
 * 列の中のスクロール位置には触れない。利用者がページを動かして列が離れていたときは戻さない。
 * `onlyBehindHeader` のときは、列の上端が見出しの裏へ入ったときだけ戻す（押し下げられたときは戻さない）。
 */
export function restoreTimelineColumn(anchor: TimelineColumnAnchor, header: HTMLElement, { onlyBehindHeader = false } = {}) {
  if (anchor.gap < ATTACHED_COLUMN_GAP.min || anchor.gap > ATTACHED_COLUMN_GAP.max) return
  const current = measureTimelineColumn(anchor.column, header)
  if (!current || (onlyBehindHeader && current.gap >= ATTACHED_COLUMN_GAP.min)) return
  const shift = Math.round(current.gap - anchor.gap)
  if (shift !== 0) window.scrollBy(0, shift)
}

/** 作業台では列内の位置とページ上の列の位置を別々に合わせる。 */
export function scrollTimelineTarget(target: HTMLElement | null, block: Alignment, topGap = 0) {
  if (!target) return
  const column = target.closest<HTMLElement>('.timeline-workbench__column')
  if (!column) {
    target.scrollIntoView?.({ block })
    return
  }

  const { top, height } = target.getBoundingClientRect()
  const columnTop = column.getBoundingClientRect().top + column.clientTop
  const sticky = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
  const precedingBand = sticky && (sticky.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING) ? sticky : null
  const bandMargin = precedingBand ? Number.parseFloat(getComputedStyle(precedingBand).marginBottom) || 0 : 0
  const gap = bandMargin + topGap
  const inset = (precedingBand?.getBoundingClientRect().height ?? 0) + gap
  const extra = block === 'center' ? Math.max(0, column.clientHeight - inset - height) / 2 : 0
  const requestedTop = column.scrollTop + top - columnTop - inset - extra
  column.scrollTop = Math.max(0, Math.min(column.scrollHeight - column.clientHeight, Math.floor(requestedTop)))
  if (precedingBand) {
    // スクロール後の帯の下端には、実際に固定された位置と小数の高さが反映される。
    const overlap = precedingBand.getBoundingClientRect().bottom + gap - target.getBoundingClientRect().top
    if (overlap > 0) column.scrollTop = Math.max(0, column.scrollTop - Math.ceil(overlap))
  }

  // ページ側の scroll-padding が、列の上端を調査の見出しの下に置く。
  column.scrollIntoView?.({ block: 'start' })
  const header = column.closest('.timeline-panel')?.querySelector('.timeline-investigation-header')?.getBoundingClientRect()
  if (header?.height) keepColumnBelowHeader(column, header.bottom)
}
