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

/** 段の見出しが、固定の見出し（高さ headerHeight）の下で、列の見えている範囲にあるか。 */
export function isTimelineHeadingVisible(heading: HTMLElement | null, header: HTMLElement, headerHeight = header.getBoundingClientRect().height) {
  if (!heading?.isConnected) return false
  const column = heading.closest<HTMLElement>('.timeline-workbench__column')
  if (!column) return false
  const headingRect = heading.getBoundingClientRect()
  const columnRect = column.getBoundingClientRect()
  const visibleTop = Math.max(header.getBoundingClientRect().top + headerHeight, columnRect.top)
  const visibleBottom = Math.min(window.innerHeight, columnRect.bottom)
  return headingRect.bottom > visibleTop && headingRect.top < visibleBottom
}

/** 直前まで見えていた段の見出しを、固定帯の高さが変わったあとも見える位置に保つ。 */
export function keepTimelineHeadingVisible(heading: HTMLElement | null, header: HTMLElement, previousHeight: number) {
  if (!heading || !isTimelineHeadingVisible(heading, header, previousHeight)) return
  const column = heading.closest<HTMLElement>('.timeline-workbench__column')!
  keepColumnBelowHeader(column, header.getBoundingClientRect().bottom)
  const band = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
  if (!band || bandShown(band, column, header)) return
  alignHeadingAndBand(heading, column, header, band)
}

/**
 * 結果を描き直す前に見えていた段の見出しを、描き直しで列が押し下げられたあとも見える位置に戻す。
 * 列の上の欄（件数の推移など）が伸び縮みしても、固定の見出しの高さは変わらないことがある。
 * ページの位置を保つブラウザでは、列が画面の外へ流れたままになる。
 */
export function restoreTimelineHeading(heading: HTMLElement | null, header: HTMLElement) {
  if (!heading?.isConnected) return
  const column = heading.closest<HTMLElement>('.timeline-workbench__column')
  if (!column) return
  keepColumnBelowHeader(column, header.getBoundingClientRect().bottom)
  const band = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
  if (isTimelineHeadingVisible(heading, header) && (!band || bandShown(band, column, header))) return
  alignHeadingAndBand(heading, column, header, band)
}

function bandShown(band: HTMLElement, column: HTMLElement, header: HTMLElement) {
  const bandRect = band.getBoundingClientRect()
  const visible = visibleColumnBounds(column, header.getBoundingClientRect().bottom)
  return bandRect.top >= visible.top && bandRect.bottom <= visible.bottom
}

function alignHeadingAndBand(heading: HTMLElement, column: HTMLElement, header: HTMLElement, band: HTMLElement | null) {
  // 見出しが見えていても、その下の帯が画面の下に押し出されることがある。
  // 段に移ったときと同じく、見出しの行を列内で合わせ、列の上端をページ側で合わせる。
  scrollTimelineTarget(heading.closest<HTMLElement>('.timeline-items__head') ?? heading, 'start')
  if (!band) return
  const alignedHeaderBottom = header.getBoundingClientRect().bottom
  const aligned = visibleColumnBounds(column, alignedHeaderBottom)
  const overflow = band.getBoundingClientRect().bottom - aligned.bottom
  const headingRoom = heading.getBoundingClientRect().top - aligned.top
  // 列内でも、見出しを残せる範囲で帯の下端を出す。
  if (overflow > 0 && headingRoom >= 1) {
    column.scrollTop += Math.min(Math.ceil(overflow), Math.floor(headingRoom))
  }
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
