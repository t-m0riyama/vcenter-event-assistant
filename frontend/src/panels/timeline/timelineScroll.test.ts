import { describe, expect, it, vi } from 'vitest'
import { scrollTimelineTarget } from './timelineScroll'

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
    [127.5, -4],
    [132, 0],
  ])('checks the actual navigation bottom after the page aligns the column (%s)', (alignedTop, correction) => {
    const { column, target, pageScroll } = workbenchColumn()
    const panel = document.createElement('div')
    panel.className = 'timeline-panel'
    const navigation = document.createElement('div')
    navigation.className = 'timeline-jump-controls'
    panel.append(navigation, column)
    vi.spyOn(navigation, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 60, 1280, 70.25))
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
