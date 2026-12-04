type Alignment = 'start' | 'center'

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

  // ページ側の scroll-padding が、列の上端を固定バーの下に置く。
  column.scrollIntoView?.({ block: 'start' })
  const navigation = column.closest('.timeline-panel')?.querySelector('.timeline-jump-controls')?.getBoundingClientRect()
  if (navigation?.height) {
    const overlap = navigation.bottom + 1 - column.getBoundingClientRect().top
    if (overlap > 0) window.scrollBy(0, -Math.ceil(overlap))
  }
}
