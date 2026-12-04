import { describe, expect, it, vi } from 'vitest'
import { keepTimelineHeadingVisible, measureTimelineColumn, restoreTimelineColumn, scrollTimelineTarget } from './timelineScroll'

function workbenchColumn({ scrollHeight = 1800, stickyHeight = 48, targetTop = 500 }: {
  scrollHeight?: number
  stickyHeight?: number
  targetTop?: number
} = {}) {
  const column = document.createElement('section')
  column.className = 'timeline-workbench__column'
  const sticky = document.createElement('div')
  sticky.setAttribute('data-workbench-sticky', '')
  const target = document.createElement('button')
  column.append(sticky, target)
  Object.defineProperties(column, {
    clientHeight: { value: 600 },
    clientTop: { value: 2 },
    scrollHeight: { value: scrollHeight },
  })
  vi.spyOn(column, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 102, 450, 600))
  vi.spyOn(sticky, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 104, 450, stickyHeight))
  vi.spyOn(target, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, targetTop, 450, 36))
  return { column, sticky, target, pageScroll: vi.spyOn(column, 'scrollIntoView'), targetScroll: vi.spyOn(target, 'scrollIntoView') }
}

describe('scrollTimelineTarget', () => {
  it('moves a row below the sticky band, then aligns the column itself with the page', () => {
    const { column, target, pageScroll, targetScroll } = workbenchColumn({ stickyHeight: 48.5 })
    column.scrollTop = 120
    pageScroll.mockImplementation(() => expect(column.scrollTop).toBe(467))
    scrollTimelineTarget(target, 'start')
    expect(pageScroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
    expect(targetScroll).not.toHaveBeenCalled()
  })

  it('preserves the gap below the band at its actual sticky position', () => {
    const { column, sticky, target } = workbenchColumn()
    sticky.style.marginBottom = '12px'
    vi.mocked(sticky.getBoundingClientRect).mockImplementation(() =>
      new DOMRect(0, column.scrollTop > 0 ? 108 : 160, 450, 48.5),
    )
    vi.mocked(target.getBoundingClientRect).mockImplementation(() => new DOMRect(0, 500 - column.scrollTop, 450, 36))
    document.body.append(column)
    try {
      scrollTimelineTarget(target, 'start')
      expect(column.scrollTop).toBe(331)
      expect(target.getBoundingClientRect().top - sticky.getBoundingClientRect().bottom).toBeGreaterThanOrEqual(12)
    } finally {
      column.remove()
    }
  })

  it('does not reserve space for the band when jumping to the heading above it', () => {
    const { column, sticky, target } = workbenchColumn({ targetTop: 110 })
    sticky.before(target)
    column.scrollTop = 120
    scrollTimelineTarget(target, 'start')
    expect(column.scrollTop).toBe(126)
  })

  it.each([
    [227.5, -4],
    [232, 0],
  ])('checks the actual investigation header bottom after the page aligns the column (%s)', (alignedTop, correction) => {
    const { column, target, pageScroll } = workbenchColumn()
    const panel = document.createElement('div')
    panel.className = 'timeline-panel'
    const header = document.createElement('section')
    header.className = 'timeline-investigation-header'
    panel.append(header, column)
    vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 60, 1280, 170.25))
    pageScroll.mockImplementation(() => {
      vi.mocked(column.getBoundingClientRect).mockReturnValue(new DOMRect(0, alignedTop, 450, 600))
    })
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      scrollTimelineTarget(target, 'start')
      if (correction) expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, correction)
      else expect(scrollBy).not.toHaveBeenCalled()
    } finally {
      scrollBy.mockRestore()
    }
  })

  it.each([
    ['last row of a long list', 1800, 1620, 1200],
    ['row in a short list', 600, 390, 0],
    ['heading already above the start', 1800, 120, 0],
  ])('keeps page alignment on the column when scrolling is limited (%s)', (_name, scrollHeight, targetTop, expected) => {
    const { column, target, pageScroll, targetScroll } = workbenchColumn({ scrollHeight, targetTop })
    scrollTimelineTarget(target, 'start')
    expect(column.scrollTop).toBe(expected)
    expect(pageScroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
    expect(targetScroll).not.toHaveBeenCalled()
  })

  it('centers an anchor in the available column height while aligning the page at the column start', () => {
    const { column, target, pageScroll, targetScroll } = workbenchColumn({ stickyHeight: 0 })
    scrollTimelineTarget(target, 'center')
    expect(column.scrollTop).toBe(114)
    expect(pageScroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
    expect(targetScroll).not.toHaveBeenCalled()
  })

  it('keeps native element alignment outside a scrolling column', () => {
    const { column, target, pageScroll, targetScroll } = workbenchColumn()
    column.classList.remove('timeline-workbench__column')
    scrollTimelineTarget(target, 'center')
    expect(targetScroll).toHaveBeenCalledExactlyOnceWith({ block: 'center' })
    expect(pageScroll).not.toHaveBeenCalled()
  })
})

it('ページの位置を合わせた後も帯の下端が切れるときは、見出しを残せる分だけ列をスクロールする', () => {
  const { column, sticky, target, pageScroll } = workbenchColumn()
  const panel = document.createElement('div')
  panel.className = 'timeline-panel'
  const header = document.createElement('section')
  header.className = 'timeline-investigation-header'
  const headingRow = document.createElement('div')
  headingRow.className = 'timeline-items__head'
  headingRow.append(target)
  sticky.before(headingRow)
  panel.append(header, column)
  document.body.append(panel)
  const headerBottom = window.innerHeight - 180
  let columnTop = headerBottom + 40
  const visibleBandBottom = () => columnTop + 190 - column.scrollTop
  vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, headerBottom - 44))
  vi.mocked(column.getBoundingClientRect).mockImplementation(() => new DOMRect(0, columnTop, 450, 360))
  vi.spyOn(headingRow, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, columnTop + 2 - column.scrollTop, 450, 48))
  vi.mocked(target.getBoundingClientRect).mockImplementation(() => new DOMRect(0, columnTop + 28 - column.scrollTop, 240, 24))
  vi.mocked(sticky.getBoundingClientRect).mockImplementation(() => new DOMRect(0, visibleBandBottom() - 40, 450, 40))
  pageScroll.mockImplementation(() => { columnTop = headerBottom + 1 })
  const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
  try {
    keepTimelineHeadingVisible(target, header, headerBottom - 74)
    expect(pageScroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
    expect(scrollBy).not.toHaveBeenCalled()
    expect(column.scrollTop).toBe(11)
    expect(sticky.getBoundingClientRect().bottom).toBe(window.innerHeight)
    expect(target.getBoundingClientRect().top).toBeGreaterThan(headerBottom)
  } finally {
    scrollBy.mockRestore()
    panel.remove()
  }
})

describe('restoreTimelineColumn', () => {
  function attachedColumn(gap: number) {
    const header = document.createElement('section')
    vi.spyOn(header, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 44, 1280, 170))
    const column = document.createElement('section')
    column.className = 'timeline-workbench__column'
    const heading = document.createElement('h3')
    column.append(heading)
    document.body.append(header, column)
    let top = 214 + gap
    vi.spyOn(column, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, top, 450, 360))
    const anchor = measureTimelineColumn(heading, header)!
    return { header, column, anchor, move: (shift: number) => { top += shift } }
  }

  it.each([
    [-2, 289.6, 290],
    [4, -120, -120],
  ])('列が見出しに接していたら（差 %s px）、動いた分だけページを戻す', (gap, shift, scrolled) => {
    const { header, column, anchor, move } = attachedColumn(gap)
    expect(anchor.gap).toBe(gap)
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      move(shift)
      restoreTimelineColumn(anchor, header)
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, scrolled)
    } finally {
      scrollBy.mockRestore()
      header.remove()
      column.remove()
    }
  })

  it.each([-3, 5])('列が見出しから離れていたら（差 %s px）、戻さない', (gap) => {
    const { header, column, anchor, move } = attachedColumn(gap)
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      move(290)
      restoreTimelineColumn(anchor, header)
      expect(scrollBy).not.toHaveBeenCalled()
    } finally {
      scrollBy.mockRestore()
      header.remove()
      column.remove()
    }
  })

  it.each([
    ['押し下げられた', 290, false],
    ['見出しの裏へ 2px だけ入った', -4, false],
    ['見出しの裏へ引き上げられた', -246, true],
  ])('見出しの裏だけを戻すときは、列が%sとき（ずれ %s px、戻す: %s）', (_name, shift, restored) => {
    const { header, column, anchor, move } = attachedColumn(2)
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      move(shift)
      restoreTimelineColumn(anchor, header, { onlyBehindHeader: true })
      if (restored) expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, shift)
      else expect(scrollBy).not.toHaveBeenCalled()
    } finally {
      scrollBy.mockRestore()
      header.remove()
      column.remove()
    }
  })

  it('描き直しで列が置き換わっていたら戻さない', () => {
    const { header, column, anchor, move } = attachedColumn(2)
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      column.remove()
      move(290)
      restoreTimelineColumn(anchor, header)
      expect(scrollBy).not.toHaveBeenCalled()
    } finally {
      scrollBy.mockRestore()
      header.remove()
    }
  })

  it('作業台の列の外の見出しは測らない', () => {
    const header = document.createElement('section')
    const heading = document.createElement('h3')
    document.body.append(heading)
    try {
      expect(measureTimelineColumn(heading, header)).toBeNull()
      expect(measureTimelineColumn(null, header)).toBeNull()
    } finally {
      heading.remove()
    }
  })
})
