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

/**
 * 直前まで見えていた段の見出しを、固定帯の高さが変わったあとも見える位置に保つ。
 * 段の見出しが作業台の列の中で見えていて、合わせ直しを受け持ったときに true を返す。
 */
export function keepTimelineHeadingVisible(heading: HTMLElement | null, header: HTMLElement, previousHeight: number) {
  if (!heading?.isConnected) return false
  const column = heading.closest<HTMLElement>('.timeline-workbench__column')
  if (!column) return false
  const headerRect = header.getBoundingClientRect()
  const headingRect = heading.getBoundingClientRect()
  const columnRect = column.getBoundingClientRect()
  const visibleTop = Math.max(headerRect.top + previousHeight, columnRect.top)
  const visibleBottom = Math.min(window.innerHeight, columnRect.bottom)
  if (headingRect.bottom <= visibleTop || headingRect.top >= visibleBottom) return false

  keepColumnBelowHeader(column, headerRect.bottom)
  const band = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
  if (!band) return true
  const bandRect = band.getBoundingClientRect()
  const visible = visibleColumnBounds(column, headerRect.bottom)
  if (bandRect.top >= visible.top && bandRect.bottom <= visible.bottom) return true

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
  return true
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

/**
 * 移動先（一覧の行など）が今の画面に見えているか。行の縦の中央が、固定の見出しの下で画面に入っていれば見えているとする。
 * 2 列の作業台では列の見える範囲（列の上端に固定した強調の帯の下）で判定する。描かれていない（高さ 0 の）ときは見えていない。
 */
export function isTimelineTargetInView(target: HTMLElement | null, header: HTMLElement) {
  if (!target?.isConnected) return false
  const rect = target.getBoundingClientRect()
  if (rect.height === 0) return false
  const headerBottom = header.getBoundingClientRect().bottom
  let top = headerBottom
  let bottom = window.innerHeight
  const column = target.closest<HTMLElement>('.timeline-workbench__column')
  if (column) {
    const visible = visibleColumnBounds(column, headerBottom)
    const band = column.querySelector<HTMLElement>(':scope > [data-workbench-sticky]')
    const bandRect = band && !band.contains(target) ? band.getBoundingClientRect() : null
    top = Math.max(visible.top, bandRect && bandRect.height > 0 ? bandRect.bottom : visible.top)
    bottom = visible.bottom
  }
  const center = rect.top + rect.height / 2
  return center >= top && center <= bottom
}

const isAttachedGap = (gap: number) => gap >= ATTACHED_COLUMN_GAP.min && gap <= ATTACHED_COLUMN_GAP.max

/**
 * 2 列の作業台で、今の段の列が固定の見出しのすぐ下に接していたかを覚え、描き直しで動いた列を戻す。
 *
 * ふだんはページのスクロールのたびに列の位置を測り直す（利用者がページを動かしたら戻さない）。
 * 読み直しの結果を待つ間に見出しが縮んで列が下へ離れたときだけ、離れたのは利用者の移動ではないので、
 * 結果が届くまではスクロールを動いた量で追う。結果が届く前に scroll の通知が来ても、結果での戻しが効く。
 */
export function createTimelineColumnTracker({ header, getHeading, isLoading, isCondensed, onHeaderHeight }: {
  header: HTMLElement
  /** 今の段の移動先（見出しや行）。列はこれを含む作業台の列。 */
  getHeading: () => HTMLElement | null
  /** 読み直しの結果を待っているか。 */
  isLoading: () => boolean
  /** 固定された見出しを 1 行に縮めて見せているか（Issue #546）。 */
  isCondensed?: () => boolean
  /** 固定の見出しの高さを測るたびに呼ぶ（CSS の変数を合わせる）。 */
  onHeaderHeight?: (height: number) => void
}) {
  let previousHeaderHeight = 0
  let previousCondensed = false
  /**
   * 縮めた・開いた直後の、接していたときの差と、そのときのページの位置と、既定のアンカーが動かすはずの量（見出しの高さの変化）。
   * アンカーの戻しを待つ間（2 描画）だけ持ち、その量と一致したページの移動だけを利用者の移動と取り違えない。
   */
  let condensedHold: { gap: number; scrollY: number; shift: number } | null = null
  const holdForAnchoring = (gap: number, shift: number) => {
    const hold = { gap, scrollY: window.scrollY, shift }
    condensedHold = hold
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (condensedHold === hold) condensedHold = null
    }))
  }
  /**
   * 作業台の列（どちらの列も上端は同じ）と見出しの差。段の移動先が列に無いとき（強調で行へ移ったときなど）にも、
   * 見出しを縮めたときに列を見出しのすぐ下に保つために、ページのスクロールのたびに測る。
   */
  let workbenchAnchor: TimelineColumnAnchor | null = null
  const workbenchColumns = () => Array.from(header.parentElement?.querySelectorAll<HTMLElement>('.timeline-workbench__column') ?? [])
  /**
   * 列の中の位置。`intended` は丸める前の位置で、縮めた・開いたときに先頭（0）や末尾に丸められて失った量を覚える
   * （縮めて開き直すと元の位置に戻すため）。`actual` はそのときの実際の位置で、利用者が列を動かしたら覚えを捨てる。
   */
  let columnPositions = new Map<HTMLElement, { intended: number; actual: number }>()
  /** 利用者が動かしていなければ丸める前の位置、動かしていれば今の位置。 */
  const intendedScrollTop = (column: HTMLElement) => {
    const recorded = columnPositions.get(column)
    if (!recorded) return column.scrollTop
    const max = column.scrollHeight - column.clientHeight
    // 列の高さが変わると、ブラウザが先に丸めることもある（丸めだけで変わったときも覚えを使う）。
    const untouched = column.scrollTop === recorded.actual || column.scrollTop === Math.max(0, Math.min(recorded.intended, max))
    return untouched ? recorded.intended : column.scrollTop
  }
  const measureWorkbench = () => {
    const columns = workbenchColumns()
    workbenchAnchor = columns[0] ? measureTimelineColumn(columns[0], header) : null
    columnPositions = new Map(columns.map((column) => [column, { intended: intendedScrollTop(column), actual: column.scrollTop }]))
  }
  let anchor: TimelineColumnAnchor | null = null
  /** 見出しが縮む前の、接していたときの差と、そのときのページの位置。 */
  let held: { gap: number; scrollY: number } | null = null
  const measureHeaderHeight = () => Math.ceil(header.getBoundingClientRect().height) || header.offsetHeight
  /** 追跡をやめ、覚えを実測で取り直す（追跡上の値を残さない）。 */
  const remeasure = () => {
    held = null
    anchor = measureTimelineColumn(getHeading(), header)
  }

  const headerResized = (previousHeight: number) => {
    const before = window.scrollY
    const wasAttached = anchor !== null && isAttachedGap(anchor.gap)
    const headingHandled = keepTimelineHeadingVisible(getHeading(), header, previousHeight)
    if (!headingHandled) {
      if (!anchor) return
      // 見出しに接していた列が伸びた見出しの裏に入ったら、入った分だけページを戻す（押し下げられたときは戻さない）。
      restoreTimelineColumn(anchor, header, { onlyBehindHeader: true })
    }
    const moved = window.scrollY - before
    // 段の見出しを見えるように合わせ直してページを動かしたときは、合わせた位置を覚える。
    // 見出しが見えていてページを動かさなかったとき（読み直しに失敗して一覧が空のときなど）は、見えていないときと同じに扱う。
    // そうしないと、見出しの縮みで列が下へ離れた位置を覚えてしまい、結果が届いても戻せない。
    if (headingHandled && moved !== 0) {
      remeasure()
      return
    }
    if (!anchor) {
      remeasure()
      return
    }
    if (held) {
      // 戻しで動いたページは利用者の移動ではないので、追跡の基準を同じだけずらす。
      held = { gap: held.gap, scrollY: held.scrollY + moved }
      return
    }
    // 読み直しの結果を待つ間に、接していた列が見出しの縮みで下へ離れたときだけ追跡を始める。
    const current = measureTimelineColumn(anchor.column, header)
    if (wasAttached && moved === 0 && isLoading() && current && current.gap > ATTACHED_COLUMN_GAP.max) {
      held = { gap: anchor.gap, scrollY: window.scrollY }
      return
    }
    // それ以外は、scroll の通知を待たずに今の位置を覚える。
    remeasure()
  }

  /**
   * 固定された見出しを縮めたとき・縮めた見出しを開いたとき（Issue #546）。縮めるのは段への移動や強調で列の中の行へ
   * 移った直後が多く、段の見出しへ合わせ直すと、読んでいる行が列の外へ送られる。接していた列は見出しのすぐ下に保ち
   * （既定のアンカーがページを動かして列が離れても、両向きに戻す）。列の上端が動いた分だけ列の中を逆に送り、列の中の内容を
   * 画面上で止める（縮めたときは上に見える範囲が増え、開いたときは上の分だけが隠れる。縮めて開き直すと元の位置に戻る）。
   */
  const headerCondenseChanged = (heightChange: number) => {
    const attached = [anchor, workbenchAnchor].find((candidate) => candidate && isAttachedGap(candidate.gap)) ?? null
    if (attached) restoreTimelineColumn(attached, header)
    if (attached) {
      for (const column of workbenchColumns()) {
        // 先頭や末尾で送りきれなかった量も覚えておき、逆向きに送るときに足し戻す（縮めて開き直すと元の位置に戻る）。
        const intended = intendedScrollTop(column) + heightChange
        const max = column.scrollHeight - column.clientHeight
        column.scrollTop = Math.max(0, Math.min(max, intended))
        columnPositions.set(column, { intended, actual: column.scrollTop })
      }
    }
    remeasure()
    // 既定のスクロールのアンカーは、ページの戻しを ResizeObserver のあとに行い、次の scroll の通知で届くことがある。
    if (attached) holdForAnchoring(attached.gap, heightChange)
  }

  /** 固定の見出しの高さを測り、変わっていたら列を合わせる（ResizeObserver から呼ぶ）。 */
  const syncHeader = () => {
    const height = measureHeaderHeight()
    const condensed = isCondensed?.() ?? false
    onHeaderHeight?.(height)
    if (height && previousHeaderHeight > 0 && height !== previousHeaderHeight) {
      if (condensed !== previousCondensed && isLoading()) {
        // 読み込み中は PR #496 の追跡（結果が届いてから列を戻す）を続ける。アンカーの戻しだけは利用者の移動と取り違えない。
        headerResized(previousHeaderHeight)
        if (held) holdForAnchoring(held.gap, height - previousHeaderHeight)
      } else if (condensed !== previousCondensed) {
        headerCondenseChanged(height - previousHeaderHeight)
      } else {
        headerResized(previousHeaderHeight)
      }
    }
    previousHeaderHeight = height
    previousCondensed = condensed
    measureWorkbench()
  }

  /**
   * 同じ描画では scroll の通知や描画後の処理が ResizeObserver より先に走る。
   * 見出しの高さが変わっていたら、測る前に先にその変化を扱う。扱わずに測ると、見出しの変化で動いた列の位置を覚えてしまう。
   */
  const syncPendingHeader = () => {
    if (previousHeaderHeight > 0 && measureHeaderHeight() !== previousHeaderHeight) syncHeader()
  }

  return {
    get anchor() {
      return anchor
    },
    syncHeader,
    /** ページのスクロールの通知で、列の位置を覚え直す。 */
    pageScrolled() {
      syncPendingHeader()
      const pendingHold = condensedHold
      condensedHold = null
      // 縮んだ量と同じだけページが動いたときだけ、アンカーの戻しとみなす（違う量は利用者の移動）。
      const hold = pendingHold && Math.abs(window.scrollY - pendingHold.scrollY - pendingHold.shift) <= 1 ? pendingHold : null
      if (hold && held) {
        held = { gap: held.gap, scrollY: held.scrollY + hold.shift }
        if (anchor) anchor = { column: anchor.column, gap: held.gap - (window.scrollY - held.scrollY) }
        measureWorkbench()
        return
      }
      const holdColumn = hold && (anchor ?? workbenchAnchor)?.column
      if (hold && holdColumn?.isConnected) {
        const current = measureTimelineColumn(holdColumn, header)
        if (current && !isAttachedGap(current.gap)) {
          restoreTimelineColumn({ column: holdColumn, gap: hold.gap }, header)
          remeasure()
          measureWorkbench()
          return
        }
      }
      const measured = measureTimelineColumn(getHeading(), header)
      if (held && anchor?.column.isConnected && !(measured && isAttachedGap(measured.gap))) {
        anchor = { column: anchor.column, gap: held.gap - (window.scrollY - held.scrollY) }
        measureWorkbench()
        return
      }
      // 列がまた見出しに接したら（利用者が付け直したなど）、追跡をやめて実測に戻す。
      held = null
      anchor = measured
      measureWorkbench()
    },
    /** 段に移った直後など、今の位置を覚え直す。 */
    remember() {
      syncPendingHeader()
      remeasure()
      measureWorkbench()
    },
    /**
     * 結果が替わって列が動いた分を戻す。同じ条件の読み直しでは両向きに戻し、
     * そうでなければ列が見出しの裏へ引き上げられたときだけ戻す。
     */
    restoreAfterResult(sameRequest: boolean) {
      if (anchor) restoreTimelineColumn(anchor, header, { onlyBehindHeader: !sameRequest })
    },
    /** 読み込みが終わったら（結果が替わらない失敗でも）、追跡を終えて実測に戻す。 */
    finishLoading() {
      // また失敗してエラーの注記が戻ると、同じ描画で見出しが伸びる。見出しの変化を先に扱ってから実測に戻す。
      syncPendingHeader()
      if (held) remeasure()
    },
  }
}

export type TimelineColumnTracker = ReturnType<typeof createTimelineColumnTracker>
