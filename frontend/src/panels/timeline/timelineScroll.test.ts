import { describe, expect, it, vi } from 'vitest'
import { createTimelineColumnTracker, isTimelineTargetInView, keepTimelineHeadingVisible, measureTimelineColumn, restoreTimelineColumn, scrollTimelineTarget } from './timelineScroll'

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

describe('isTimelineTargetInView', () => {
  const header = () => {
    const element = document.createElement('section')
    vi.spyOn(element, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1280, 90))
    return element
  }

  it.each([
    ['列の見える範囲（帯の下）', 400, true],
    ['列の上端に固定した強調の帯の裏', 120, false],
    ['列の下端より下', 720, false],
  ])('2 列の作業台では、列の見える範囲で判定する（%s）', (_name, top, inView) => {
    // 列は 102〜702、帯は 104〜152。
    const { column, target } = workbenchColumn({ targetTop: top })
    document.body.append(column)
    try {
      expect(isTimelineTargetInView(target, header())).toBe(inView)
    } finally {
      column.remove()
    }
  })

  it('列の外では、固定の見出しの下で画面に入っているかで判定し、描かれていなければ見えていない', () => {
    const target = document.createElement('button')
    document.body.append(target)
    const rect = vi.spyOn(target, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 60, 300, 20))
    try {
      // 中央（70）が見出しの下端（90）より上なので、見出しの裏に隠れている。
      expect(isTimelineTargetInView(target, header())).toBe(false)
      rect.mockReturnValue(new DOMRect(0, 300, 300, 20))
      expect(isTimelineTargetInView(target, header())).toBe(true)
      rect.mockReturnValue(new DOMRect(0, 0, 0, 0))
      expect(isTimelineTargetInView(target, header())).toBe(false)
      expect(isTimelineTargetInView(null, header())).toBe(false)
    } finally {
      target.remove()
    }
  })
})

describe('createTimelineColumnTracker', () => {
  /**
   * 固定の見出し（ページの上端に固定）と、その下の作業台の列だけのページ。
   * 列のページ上の位置（columnTop）と見出しの高さ（headerHeight）を書き換えて、描き直しを真似る。
   */
  function trackedPage({ headingVisible = false, withBand = false, headingOutsideColumn = false } = {}) {
    const page = { scrollY: 800, headerHeight: 300, columnTop: 1102, loading: false, condensed: false }
    const header = document.createElement('section')
    const column = document.createElement('section')
    column.className = 'timeline-workbench__column'
    // 列の高さは画面の下端までで、見出しが縮むと伸びる（全体の見出しの高さ 300px のとき 488px）。
    Object.defineProperties(column, {
      scrollHeight: { value: 3000 },
      clientHeight: { get: () => 788 - page.headerHeight },
    })
    // ふだんは、段の見出しは列の中で上へ送られていて見えない（見出しの高さの変化で見出しには合わせない）。
    // headingVisible では、見出しが列の上端の近くに見えている（読み直しに失敗して一覧が空のときなど）。
    const heading = document.createElement('h3')
    column.append(heading)
    // 段の移動先が列の外（条件の欄など）にあり、強調で列の中の行へ移ったとき。
    if (headingOutsideColumn) document.body.append(heading)
    if (withBand) {
      // 列の上端に固定する強調の帯。見出しの縮みの前の高さで測ると、画面の下に押し出されて見える位置にある。
      const band = document.createElement('div')
      band.setAttribute('data-workbench-sticky', '')
      column.prepend(band)
      vi.spyOn(band, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 2000, 450, 40))
    }
    document.body.append(header, column)
    vi.spyOn(header, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 0, 1280, page.headerHeight))
    vi.spyOn(column, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, page.columnTop - page.scrollY, 450, 488))
    vi.spyOn(heading, 'getBoundingClientRect').mockImplementation(
      () => new DOMRect(0, page.columnTop - page.scrollY + (headingVisible ? 60 : -1000), 450, 24),
    )
    vi.spyOn(window, 'scrollY', 'get').mockImplementation(() => page.scrollY)
    vi.spyOn(window, 'scrollBy').mockImplementation(((_x: number, y: number) => {
      page.scrollY += y
    }) as typeof window.scrollBy)
    const tracker = createTimelineColumnTracker({
      header, getHeading: () => heading, isLoading: () => page.loading, isCondensed: () => page.condensed,
    })
    tracker.syncHeader()
    tracker.remember()
    const gap = () => page.columnTop - page.scrollY - page.headerHeight
    /** 見出しが 70px 縮み、見出しに接していた列が 29px 下へ離れる（ページの位置は変わらない）。 */
    const shrinkHeader = () => {
      page.headerHeight -= 70
      page.columnTop -= 41
    }
    /** ページを動かし、scroll の通知を届ける。 */
    const scrollPage = (amount: number) => {
      page.scrollY += amount
      tracker.pageScrolled()
    }
    const cleanup = () => {
      header.remove()
      column.remove()
      heading.remove()
      vi.restoreAllMocks()
    }
    return { page, tracker, gap, scrollPage, shrinkHeader, cleanup, column }
  }

  describe('固定された見出しを縮めたとき（Issue #546）', () => {
    it.each([
      { anchoring: false, label: 'ページの位置を保つ' },
      { anchoring: true, label: '既定のアンカー' },
    ])('接していた列を縮んだ・開いた見出しのすぐ下に保ち、見えていた行を隠さない（$label）', ({ anchoring }) => {
      const { page, tracker, gap, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
      try {
        column.scrollTop = 300
        expect(gap()).toBe(2)
        // 見出しが 130px 縮む。見出しは流れの中にあるので、列も同じだけ上へ詰まる。
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        if (anchoring) {
          // 既定のアンカーは、詰まった分だけページを上へ戻す（列は画面上で止まり、見出しから離れる）。
          page.scrollY -= 130
          tracker.pageScrolled()
        }
        tracker.syncHeader()
        expect(gap()).toBeGreaterThanOrEqual(-2)
        expect(gap()).toBeLessThanOrEqual(4)
        // 段の見出しへ合わせ直さない。列の上端が上がった分だけ列の中を戻し、内容を画面上で止める。
        expect(column.scrollTop).toBe(170)
        expect(tracker.anchor?.gap).toBe(gap())

        // 「全体を表示」で開くと、逆向きに同じだけ送り、縮めて開き直すと元の位置に戻る。
        page.condensed = false
        page.headerHeight += 130
        page.columnTop += 130
        if (anchoring) {
          page.scrollY += 130
          tracker.pageScrolled()
        }
        tracker.syncHeader()
        expect(gap()).toBeGreaterThanOrEqual(-2)
        expect(gap()).toBeLessThanOrEqual(4)
        expect(column.scrollTop).toBe(300)

        // 縮める・開くを繰り返しても、列の中の位置は進まない。
        for (let i = 0; i < 4; i++) {
          page.condensed = !page.condensed
          const change = page.condensed ? -130 : 130
          page.headerHeight += change
          page.columnTop += change
          tracker.syncHeader()
        }
        expect(column.scrollTop).toBe(300)
      } finally {
        cleanup()
      }
    })

    it.each([
      { label: '縮めたとき', change: -130 },
      { label: '開いたとき', change: 130 },
    ])('$label、アンカーの戻しと違う量の利用者のスクロールは戻さない', ({ change }) => {
      const { page, tracker, gap, cleanup } = trackedPage({ headingVisible: true, withBand: true })
      try {
        if (change > 0) {
          page.condensed = true
          page.headerHeight -= change
          page.columnTop -= change
          tracker.syncHeader()
          expect(gap()).toBe(2)
        }
        page.condensed = change < 0
        page.headerHeight += change
        page.columnTop += change
        tracker.syncHeader()
        expect(gap()).toBe(2)
        // 2 描画のうちに、縮んだ量と違う量だけ利用者がページを動かした。
        page.scrollY -= 50
        tracker.pageScrolled()
        expect(gap()).toBe(52)
        expect(tracker.anchor?.gap).toBe(52)
      } finally {
        cleanup()
      }
    })

    it.each([false, true])('読み込み中に、縮めた・開いたの切り替えとエラーの帯の高さの変化が同時に起きても、読み込み中の追跡を続け、結果で列を戻す（アンカー: %s）', (anchoring) => {
      const { page, tracker, gap, scrollPage, cleanup } = trackedPage()
      try {
        expect(gap()).toBe(2)
        page.loading = true
        // エラーの帯（70px）が消えると同時に縮める（130px）。列は 29px 押し下げられて離れる。
        page.condensed = true
        page.headerHeight -= 200
        page.columnTop -= 171
        tracker.syncHeader()
        expect(gap()).toBe(31)
        // 離れた位置ではなく、接していたときの差を覚えている（PR #496 の読み込み中の追跡）。
        expect(tracker.anchor?.gap).toBe(2)
        if (anchoring) {
          // 既定のアンカーの戻し（縮んだ量）は、利用者の移動として数えない。
          page.scrollY -= 200
          tracker.pageScrolled()
          expect(tracker.anchor?.gap).toBe(2)
        }
        scrollPage(1)
        // 結果が届き、列の上の欄が戻って列が 300px 押し下げられる。
        page.columnTop += 300
        tracker.restoreAfterResult(true)
        page.loading = false
        tracker.finishLoading()
        expect(gap()).toBeGreaterThanOrEqual(-2)
        expect(gap()).toBeLessThanOrEqual(4)
      } finally {
        cleanup()
      }
    })

    it('列が末尾にあり、伸びた列をブラウザが先に丸めても、二重に送らない', () => {
      const { page, tracker, gap, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
      try {
        column.scrollTop = 3000 - 488
        tracker.remember()
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        // 列が 130px 伸び、ブラウザが末尾の位置に丸める（内容はすでに画面上で止まっている）。
        column.scrollTop = 3000 - 618
        tracker.syncHeader()
        expect(gap()).toBe(2)
        expect(column.scrollTop).toBe(3000 - 618)
        page.condensed = false
        page.headerHeight += 130
        page.columnTop += 130
        tracker.syncHeader()
        expect(column.scrollTop).toBe(3000 - 488)
      } finally {
        cleanup()
      }
    })

    describe('列が先頭の近くにあり、縮めた分を送りきれないとき', () => {
      const condense = (page: { condensed: boolean; headerHeight: number; columnTop: number }, tracker: { syncHeader(): void }) => {
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        tracker.syncHeader()
      }
      const expand = (page: { condensed: boolean; headerHeight: number; columnTop: number }, tracker: { syncHeader(): void }) => {
        page.condensed = false
        page.headerHeight += 130
        page.columnTop += 130
        tracker.syncHeader()
      }

      it('開き直すと元の位置に戻り、4 回繰り返しても進まない', () => {
        const { page, tracker, gap, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
        try {
          column.scrollTop = 40
          tracker.remember()
          for (let i = 0; i < 4; i++) {
            condense(page, tracker)
            expect(gap()).toBe(2)
            expect(column.scrollTop).toBe(0)
            expand(page, tracker)
            expect(gap()).toBe(2)
            expect(column.scrollTop).toBe(40)
          }
        } finally {
          cleanup()
        }
      })

      it('既定のアンカーの戻しが次の scroll の通知で届いても、開き直すと元の位置に戻る', () => {
        const { page, tracker, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
        try {
          column.scrollTop = 40
          tracker.remember()
          for (let i = 0; i < 2; i++) {
            condense(page, tracker)
            page.scrollY -= 130
            page.columnTop += 130
            tracker.pageScrolled()
            expect(column.scrollTop).toBe(0)
            expand(page, tracker)
            page.scrollY += 130
            page.columnTop -= 130
            tracker.pageScrolled()
            expect(column.scrollTop).toBe(40)
          }
        } finally {
          cleanup()
        }
      })

      it('縮めている間に利用者が列を動かしたら、送りきれなかった分は足し戻さない', () => {
        const { page, tracker, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
        try {
          column.scrollTop = 40
          tracker.remember()
          condense(page, tracker)
          expect(column.scrollTop).toBe(0)
          column.scrollTop = 20
          expand(page, tracker)
          expect(column.scrollTop).toBe(150)
        } finally {
          cleanup()
        }
      })
    })

    it('既定のアンカーの戻しが ResizeObserver のあと（次の scroll の通知）で届いても、列を見出しのすぐ下に戻す', () => {
      const { page, tracker, gap, column, cleanup } = trackedPage({ headingVisible: true, withBand: true })
      try {
        column.scrollTop = 300
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        tracker.syncHeader()
        expect(gap()).toBe(2)
        // 描画のあとで、アンカーが詰まった分だけページを上へ戻し、scroll の通知が届く。
        page.scrollY -= 130
        tracker.pageScrolled()
        expect(gap()).toBeGreaterThanOrEqual(-2)
        expect(gap()).toBeLessThanOrEqual(4)
        expect(column.scrollTop).toBe(170)
        // その後の利用者のスクロールは、ふだんどおり覚え直す（戻さない）。
        page.scrollY -= 50
        tracker.pageScrolled()
        expect(gap()).toBeGreaterThan(40)
        expect(tracker.anchor?.gap).toBe(gap())
      } finally {
        cleanup()
      }
    })

    it.each([false, true])('段の移動先が列の外でも、接していた作業台の列を見出しのすぐ下に保つ（アンカー: %s）', (anchoring) => {
      const { page, tracker, gap, scrollPage, cleanup } = trackedPage({ headingOutsideColumn: true })
      try {
        expect(tracker.anchor).toBeNull()
        // 強調で行へ移り、ページが動いて列が見出しに接した。
        scrollPage(0)
        expect(gap()).toBe(2)
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        tracker.syncHeader()
        if (anchoring) {
          page.scrollY -= 130
          tracker.pageScrolled()
        }
        expect(gap()).toBeGreaterThanOrEqual(-2)
        expect(gap()).toBeLessThanOrEqual(4)
      } finally {
        cleanup()
      }
    })

    it('列が見出しから離れていたら、縮めてもページを動かさない', () => {
      const { page, tracker, scrollPage, cleanup } = trackedPage()
      try {
        scrollPage(-200)
        const scrollY = page.scrollY
        page.condensed = true
        page.headerHeight -= 130
        page.columnTop -= 130
        tracker.syncHeader()
        expect(page.scrollY).toBe(scrollY)
      } finally {
        cleanup()
      }
    })
  })

  it('読み直しを待つ間に見出しが縮んで列が離れたあと、結果の前に scroll が来ても、結果で列を見出しの下へ戻す', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      expect(gap()).toBe(2)
      page.loading = true
      // エラーが消えて見出しが 70px 縮み、列は 29px 押し下げられて離れる。
      shrinkHeader()
      tracker.syncHeader()
      expect(gap()).toBe(31)
      scrollPage(1)
      // 結果が届き、列の上の欄が戻って列が 300px 押し下げられる。
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      page.loading = false
      tracker.finishLoading()
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  /**
   * 段の見出しが列の中で見えているときに、読み直しを待つ間に見出しが 70px 縮む（既定のスクロールのアンカー）。
   * アンカーはページを 70px 上へ戻すので、列は画面上でほぼ止まり、見出しの下端から 29px 離れる。
   * その移動で scroll の通知が届き、同じ描画の ResizeObserver より先に扱われる。
   */
  function shrinkHeaderWithAnchoring({ page, tracker }: ReturnType<typeof trackedPage>) {
    page.headerHeight -= 70
    page.columnTop -= 111
    page.scrollY -= 70
    tracker.pageScrolled()
    tracker.syncHeader()
  }

  it('段の見出しが列の中で見えていても、読み直しを待つ間に見出しが縮んで列が離れたら、結果で列を見出しの下へ戻す', () => {
    const tracked = trackedPage({ headingVisible: true })
    const { page, tracker, gap, cleanup } = tracked
    try {
      expect(gap()).toBe(2)
      page.loading = true
      shrinkHeaderWithAnchoring(tracked)
      expect(gap()).toBe(31)
      // 離れた位置ではなく、接していたときの差を覚えている。
      expect(tracker.anchor?.gap).toBe(2)
      // 結果が届き、列の上の欄が戻って列が 300px 押し下げられる。
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      page.loading = false
      tracker.finishLoading()
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('追跡中に見出しが伸びても、段の見出しが見えていてページが動かなければ、追跡を続けて結果で列を戻す', () => {
    const tracked = trackedPage({ headingVisible: true })
    const { page, tracker, gap, cleanup } = tracked
    try {
      page.loading = true
      shrinkHeaderWithAnchoring(tracked)
      // 状態の行が伸びて見出しが 20px 高くなる。列はまだ見出しの下に離れていて、ページは動かない。
      const scrollY = page.scrollY
      page.headerHeight += 20
      tracker.syncHeader()
      expect(page.scrollY).toBe(scrollY)
      expect(tracker.anchor?.gap).toBe(2)
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      page.loading = false
      tracker.finishLoading()
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('見出しの縮みと同じ描画で scroll の通知が先に届いても、見出しの変化を先に扱う', () => {
    const { page, tracker, gap, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      // ResizeObserver より先に scroll の通知が届く。
      tracker.pageScrolled()
      tracker.syncHeader()
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('読み込み中でないときに見出しが縮み、利用者が列を付け直したあと見出しが伸びたら、見出しの裏に入った列を戻す', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      // 注記を閉じて見出しが 70px 縮み、列は離れる。
      shrinkHeader()
      tracker.syncHeader()
      expect(gap()).toBe(31)
      // 利用者が手でページを送り、列を見出しに付け直す。
      scrollPage(29)
      expect(gap()).toBe(2)
      // 注記を開き直すと見出しが 70px 伸びる。列は見出しの裏に入るので、入った分だけ戻す。
      page.headerHeight = 300
      tracker.syncHeader()
      expect(gap()).toBe(2)
    } finally {
      cleanup()
    }
  })

  it('追跡中に見出しが縮んでから伸びて戻しがページを動かしても、追跡の基準をずらして次の結果で戻す', () => {
    const { page, tracker, gap, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      expect(gap()).toBe(31)
      // 見出しが 80px 伸びる（縮んだ 70px より 10px 多い）。列は見出しの裏に入り、戻しがページを 51px 戻す。
      page.headerHeight = 310
      tracker.syncHeader()
      expect(gap()).toBe(2)
      // 戻しの scroll の通知が届く前に、見出しがまた 10px 縮んで列が離れる。
      page.headerHeight = 300
      tracker.syncHeader()
      expect(gap()).toBe(12)
      tracker.pageScrolled()
      // 結果が届き、列が 300px 押し下げられる。
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('読み直しが失敗して結果が替わらなくても、読み込みが終わったら追跡をやめて実測に戻す', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(1)
      page.loading = false
      tracker.finishLoading()
      expect(tracker.anchor?.gap).toBe(gap())
      expect(gap()).toBe(30)
    } finally {
      cleanup()
    }
  })

  it('読み込み中でないときに見出しが縮んだら、追跡せず、scroll の通知を待たずに実測を覚える', () => {
    const { tracker, gap, shrinkHeader, cleanup } = trackedPage()
    try {
      // 注記を閉じて見出しが縮む。
      shrinkHeader()
      tracker.syncHeader()
      expect(tracker.anchor?.gap).toBe(gap())
      expect(gap()).toBe(31)
    } finally {
      cleanup()
    }
  })

  it('追跡中に利用者が列を見出しに付け直したら、追跡をやめて実測に戻す', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(29)
      expect(tracker.anchor?.gap).toBe(2)
      // 見出しが伸びて列が見出しの裏に入ったら、入った分だけ戻す。
      page.headerHeight = 300
      tracker.syncHeader()
      expect(gap()).toBe(2)
    } finally {
      cleanup()
    }
  })

  it('もともと列が見出しから離れていたら、読み込み中に見出しが縮んでも追跡しない', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      // 利用者がページを戻して列を 50px 離しておく。
      scrollPage(-48)
      expect(gap()).toBe(50)
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(1)
      expect(tracker.anchor?.gap).toBe(gap())
    } finally {
      cleanup()
    }
  })

  it('再読み込みがまた失敗し、読み込みの終わりと同じ描画で見出しが伸びても、見出しの裏に入った列を戻す', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(1)
      // 失敗して data は null のまま、エラーの注記が戻って見出しが 70px 伸びる（列は動かない）。
      page.headerHeight = 300
      expect(gap()).toBe(-40)
      page.loading = false
      // 描画後の処理（finishLoading）が ResizeObserver（syncHeader）より先に走る。
      tracker.finishLoading()
      tracker.syncHeader()
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('段に移った直後に覚え直すときも、まだ扱っていない見出しの変化を先に扱う', () => {
    const { page, tracker, gap, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(1)
      page.headerHeight = 300
      tracker.remember()
      tracker.syncHeader()
      expect(gap()).toBeGreaterThanOrEqual(-2)
      expect(gap()).toBeLessThanOrEqual(4)
    } finally {
      cleanup()
    }
  })

  it('利用者がページを大きく動かしたら、結果が替わっても戻さない', () => {
    const { page, tracker, scrollPage, shrinkHeader, cleanup } = trackedPage()
    try {
      page.loading = true
      shrinkHeader()
      tracker.syncHeader()
      scrollPage(100)
      const offset = page.scrollY
      page.columnTop += 300
      tracker.restoreAfterResult(true)
      expect(page.scrollY).toBe(offset)
    } finally {
      cleanup()
    }
  })
})
