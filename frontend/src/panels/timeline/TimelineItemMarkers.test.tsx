import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { TimelineViewItem } from '../../api/schemas'
import { TimelineItemMarkers } from './TimelineItemMarkers'

const buckets = ['00:30', '00:40', '00:50'].map((time) => ({
  bucket_start_utc: `2026-03-22T${time}:00Z`,
  event_total: 0,
  event_notable: 0,
  alert: 0,
  metric_breach: 0,
  log_error: 0,
}))

const older: TimelineViewItem = {
  id: 'event:1', kind: 'event', timestamp_utc: '2026-03-22T00:50:00Z',
  title: '接続が切断された', level: 'critical', count: 1, ref: {},
}
const latest: TimelineViewItem = {
  ...older, id: 'event:2', timestamp_utc: '2026-03-22T00:52:00Z', title: '再接続に失敗した', level: 'error',
}
const exampleItems = [older, latest, { ...older, title: '接続を再試行した', id: 'event:3', timestamp_utc: '2026-03-22T00:31:00Z', level: 'error' as const }]
const props = {
  items: exampleItems,
  sortedItems: [exampleItems[2], older, latest],
  buckets,
  bucketSeconds: 600,
  toUtc: '2026-03-22T00:55:00Z',
  timeZone: 'Asia/Kolkata',
  anchorUtc: null,
  truncatedItemCount: null,
  truncatedConfigChangeCount: null,
  onHighlight: vi.fn(),
}

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'TimelinePanel.css'), 'utf8')
const tooltip = (container: HTMLElement) => container.querySelector<HTMLElement>('.timeline-item-markers__detail')
const declarations = (selector: string) => css.split(`\n${selector} {`)[1]?.split('}')[0] ?? ''

describe('TimelineItemMarkers', () => {
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    ['対象名と表記が同じ', '10.0.0.5', { log_host: '10.0.0.5', log_kind: 'vmkernel' }, '10.0.0.5 vmkernel'],
    ['項目の無い保存済みの結果', '10.0.0.5', {}, '10.0.0.5 vmkernel'],
    ['対象名と表記が違う', 'esx01', { log_host: '10.0.0.5', log_kind: 'vmkernel' }, 'esx01 vmkernel（10.0.0.5）'],
  ])('ログの行の説明に、対象名と表記を重ねずに出す: %s（Issue #569）', (_, name, ref, text) => {
    const log: TimelineViewItem = { ...older, id: 'log:1', kind: 'log', title: '10.0.0.5 vmkernel', entity_name: name, ref }
    const { container } = render(<TimelineItemMarkers {...props} items={[log]} sortedItems={[log]} />)
    fireEvent.mouseEnter(screen.getByRole('button', { name: /^ログ 1 件/ }))
    expect(tooltip(container)!.querySelector('.timeline-item-markers__item')?.textContent).toBe(text)
  })

  it('時間帯の中央に印を置き、複数のときだけ件数を添え、説明に表示タイムゾーンと切り詰めた終端を使う', () => {
    const { container } = render(<TimelineItemMarkers {...props} />)
    const single = screen.getByRole('button', { name: /^イベント 1 件（エラー）/ })
    const group = screen.getByRole('button', {
      name: /^イベント 2 件（クリティカル 1 件・エラー 1 件）、.*0?6:20:00.* ～ .*0?6:25:00.*。押すと出来事の一覧でこの 2 行を強調します$/,
    })
    expect(parseFloat(single.style.left)).toBeCloseTo(16.667)
    expect(parseFloat(group.style.left)).toBeCloseTo(83.333)
    expect(single).toHaveTextContent(/^$/)
    expect(group).toHaveTextContent(/^2$/)
    expect(single).toHaveClass('timeline-item-marker--error')
    expect(group).toHaveClass('timeline-item-marker--critical')

    expect(tooltip(container)).toBeNull()
    fireEvent.mouseEnter(single)
    const detail = tooltip(container)!
    expect(detail).toHaveAttribute('aria-hidden', 'true')
    expect(detail).not.toHaveAttribute('aria-live')
    expect(detail).not.toHaveAttribute('tabindex')
    expect(detail.querySelector('.timeline-item-markers__detail-scroll')).toHaveAttribute('tabindex', '-1')
    expect(within(detail).getAllByRole('listitem', { hidden: true })).toHaveLength(1)
    fireEvent.mouseLeave(screen.getByRole('region', { name: '重要な出来事と構成変更' }))
    expect(tooltip(container)).toBeNull()
    act(() => group.focus())
    expect(group).toHaveFocus()
    expect(tooltip(container)).toHaveTextContent(/イベント 2 件（クリティカル 1 件・エラー 1 件）.*0?6:20:00.*0?6:25:00.*2 行/)
    expect(within(tooltip(container)!).getAllByRole('listitem', { hidden: true })).toHaveLength(2)
    act(() => group.blur())
    expect(tooltip(container)).toBeNull()
    act(() => group.focus())
    fireEvent.click(group)
    act(() => group.blur())
    expect(within(tooltip(container)!).getAllByRole('listitem', { hidden: true })).toHaveLength(2)
    expect(props.onHighlight).toHaveBeenCalledExactlyOnceWith({
      ids: ['event:1', 'event:2'],
      kindLabel: 'イベント',
      rangeLabel: expect.stringMatching(/0?6:20:00.* ～ .*0?6:25:00/),
      count: 2,
      // 一覧の強調の当て方: レーンとバケットの範囲。終わりは期間の終わりで切る。
      lane: 'event',
      fromUtc: '2026-03-22T00:50:00.000Z',
      toUtc: '2026-03-22T00:55:00.000Z',
    })
  })

  it('説明の一覧は時刻・重大度・対象・タイトルを含み、まとめた行だけに ×n が付く', () => {
    const items = [
      { ...older, title: 'esx-a 接続が切断された', entity_name: 'esx-a', count: 2 },
      latest,
    ]
    const { container } = render(<TimelineItemMarkers {...props} items={items} sortedItems={items} />)
    const marker = screen.getByRole('button', { name: /^イベント 3 件.*この 2 行を強調します$/ })
    act(() => marker.focus())
    const detail = tooltip(container)!
    const rows = within(detail).getAllByRole('listitem', { hidden: true })

    expect(rows[0]).toHaveTextContent(/0?6:20:00.*クリティカル.*esx-a 接続が切断された ×2$/)
    expect(rows[0].textContent?.match(/esx-a/g)).toHaveLength(1)
    expect(rows[1]).toHaveTextContent(/0?6:22:00.*エラー.*再接続に失敗した$/)
    expect(rows[1]).not.toHaveTextContent(/×/)
    expect(marker).not.toHaveAccessibleName(/接続が切断された|再接続に失敗した/)
    expect(within(detail).queryByText(/ほか .* 行/)).not.toBeInTheDocument()
  })

  it('先頭の 5 行と残りの行数を表示し、説明を開いたまま並び順を切り替えられる', () => {
    const items = Array.from({ length: 7 }, (_, index) => ({
      ...older,
      id: `event:${index}`,
      timestamp_utc: `2026-03-22T00:5${index}:00Z`,
      title: `接続エラー ${index + 1}`,
      count: 3,
    }))
    const options = { ...props, items, sortedItems: items, toUtc: '2026-03-22T01:00:00Z' }
    const { container, rerender } = render(<TimelineItemMarkers {...options} />)
    const marker = screen.getByRole('button', { name: /この 7 行を強調します$/ })
    fireEvent.mouseEnter(marker)
    const titles = () => within(tooltip(container)!).getAllByRole('listitem', { hidden: true }).map(
      (row) => within(row).getByText(/^接続エラー /).textContent,
    )

    expect(titles()).toEqual([1, 2, 3, 4, 5].map((index) => `接続エラー ${index} ×3`))
    expect(within(tooltip(container)!).getByText('ほか 2 行（押すと一覧で強調します）')).toBeVisible()
    const newestFirst = [...items].reverse()
    rerender(<TimelineItemMarkers {...options} sortedItems={newestFirst} />)
    expect(titles()).toEqual([7, 6, 5, 4, 3].map((index) => `接続エラー ${index} ×3`))
    expect(within(tooltip(container)!).getByText('ほか 2 行（押すと一覧で強調します）')).toBeVisible()

    fireEvent.click(marker)
    rerender(<TimelineItemMarkers {...options} sortedItems={newestFirst} highlightedIds={new Set(items.map(({ id }) => id))} />)
    expect(within(tooltip(container)!).getByText('ほか 2 行（一覧で強調中）')).toBeVisible()
    expect(marker).toHaveAccessibleDescription(/ほか 2 行（一覧で強調中）$/)
    fireEvent.mouseEnter(marker)
    expect(within(tooltip(container)!).getByText('ほか 2 行（一覧で強調中）')).toBeVisible()
    rerender(<TimelineItemMarkers {...options} items={items.slice(0, 5)} sortedItems={items.slice(0, 5)} />)
    fireEvent.mouseEnter(screen.getByRole('button', { name: /この 5 行を強調します$/ }))
    expect(titles()).toHaveLength(5)
    expect(within(tooltip(container)!).queryByText(/ほか .* 行/)).not.toBeInTheDocument()
  })

  it('幅を測れないときは 640px を使い、実測後に全行を同じ区切りで集約して集約した印の全行を渡す', () => {
    let resize: () => void = () => { throw new Error('ResizeObserver is not connected') }
    const observe = vi.fn()
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resize = callback }
      observe = observe
      disconnect = vi.fn()
    })
    const start = Date.parse('2026-03-22T00:30:00Z')
    const at = (i: number) => new Date(start + 1000 * i).toISOString()
    const denseGrid = Array.from({ length: 120 }, (_, i) => ({ ...buckets[0], bucket_start_utc: at(i) }))
    const onHighlight = vi.fn()
    const items: TimelineViewItem[] = [
      { ...older, id: 'earliest', timestamp_utc: at(1) },
      { ...latest, id: 'latest', timestamp_utc: at(9), count: 2 },
      { ...latest, id: 'middle', timestamp_utc: at(5), count: 2 },
      { ...latest, id: 'alert', timestamp_utc: at(5), kind: 'alert', count: 1234 },
    ]
    const { container } = render(
      <TimelineItemMarkers {...props} items={items} sortedItems={items} buckets={denseGrid} bucketSeconds={1} toUtc={at(120)} onHighlight={onHighlight} />,
    )
    const track = container.querySelector('.timeline-item-marker-lane__track')!
    expect(observe).toHaveBeenCalledWith(track)
    expect(screen.getAllByRole('button', { name: /^イベント/ })).toHaveLength(2)
    const unmeasured = screen.getByRole('button', { name: /^イベント 1 件（クリティカル）/ })
    expect(parseFloat(unmeasured.style.width)).toBeCloseTo(100 * 5 / 120)
    expect(screen.getByRole('button', { name: /^イベント 4 件（エラー 4 件）/ })).toHaveTextContent(/^4$/)
    Object.defineProperty(track, 'clientWidth', { value: 240 })
    act(() => resize())

    const merged = screen.getByRole('button', {
      name: /^イベント 5 件（クリティカル 1 件・エラー 4 件）、.*0?6:00:00.* ～ .*0?6:00:12.*この 3 行/,
    })
    const alert = screen.getByRole('button', { name: /^アラート 1234 件（エラー 1234 件）/ })
    const region = within(screen.getByRole('region', { name: '重要な出来事と構成変更' }))
    expect(region.getByText('重要な出来事と構成変更')).toBeVisible()
    expect(region.getByText(
      '重大・エラー・警告と構成変更が、出来事の一覧のどの時間帯にあるかを示します。押すと一覧で該当の行を強調します。',
    )).toBeVisible()
    expect(within(alert.closest('li')!).getByText('アラート', { exact: true })).toBeVisible()
    expect(merged.style.left).toBe('5%')
    expect(alert.style.left).toBe('5%')
    expect(merged.style.width).toBe('10%')
    expect(alert.style.width).toBe('10%')
    expect(alert).toHaveTextContent(/^1234$/)
    expect(alert.firstElementChild).toHaveStyle({ fontSize: '8px' })
    expect(declarations('.timeline-item-marker')).toContain('min-width: 24px')
    expect(declarations('.timeline-item-marker')).not.toMatch(/max-width:/)
    fireEvent.click(merged)
    expect(onHighlight).toHaveBeenCalledExactlyOnceWith({
      ids: ['earliest', 'latest', 'middle'],
      kindLabel: 'イベント',
      rangeLabel: expect.stringMatching(/0?6:00:00.* ～ .*0?6:00:12/),
      count: 5,
      // 幅の都合で束ねたバケットは、先頭から末尾のバケットの終わりまでを範囲にする。
      lane: 'event',
      fromUtc: '2026-03-22T00:30:00.000Z',
      toUtc: '2026-03-22T00:30:12.000Z',
    })
    expect(merged).toHaveAccessibleName(/この 3 行を強調します$/)
    expect(alert).toHaveAccessibleName(/この 1 行を強調します$/)
  })

  it('行ごとに Tab の停止位置を一つに絞り、左右・Home・End で移動する', () => {
    const items: TimelineViewItem[] = [
      ...props.items,
      { ...latest, id: 'event:4', timestamp_utc: '2026-03-22T00:42:00Z', title: '再接続した' },
      { ...latest, id: 'alert:1', kind: 'alert', title: 'アラート発火' },
    ]
    render(<TimelineItemMarkers {...props} items={items} sortedItems={items} />)
    const [first, middle, last] = screen.getAllByRole('button', { name: /^イベント/ })
    const alert = screen.getByRole('button', { name: /^アラート/ })
    const tabStops = () => [first, middle, last, alert].filter((button) => button.tabIndex === 0)
    expect(tabStops()).toEqual([first, alert])
    const firstDescription = first.getAttribute('aria-describedby')
    const descriptions = [first, middle, last, alert].map((marker) => marker.getAttribute('aria-describedby'))
    expect(new Set(descriptions).size).toBe(4)
    expect(document.getElementById(firstDescription!)).toHaveClass('visually-hidden')
    act(() => first.focus())
    expect(first).toHaveAccessibleDescription(/接続を再試行した/)
    for (const [key, from, to, description] of [
      ['ArrowRight', first, middle, '再接続した'], ['End', middle, last, '接続が切断された.*再接続に失敗した'],
      ['ArrowLeft', last, middle, '再接続した'], ['Home', middle, first, '接続を再試行した'],
      ['ArrowLeft', first, first, '接続を再試行した'],
    ] as const) {
      fireEvent.keyDown(from, { key })
      expect(to).toHaveFocus()
      expect(to).toHaveAccessibleDescription(new RegExp(description))
      expect(tabStops()).toEqual([to, alert])
    }
    // happy-dom は Tab の既定動作を実行しないので、次の Tab 停止先にフォーカスを移す。
    act(() => alert.focus())
    expect(alert).toHaveAccessibleDescription(/アラート発火/)
    expect(alert).not.toHaveAccessibleDescription(/接続を再試行した/)
  })

  it('重大は図形用の縁と白文字用の塗りを使い、エラーは淡い地に縁と文字を使う', () => {
    expect(declarations('.timeline-item-marker--critical')).toContain('--marker-color: var(--color-critical-figure)')
    expect(declarations('.timeline-item-marker--critical')).toContain('--marker-fill: var(--color-critical)')
    expect(declarations('.timeline-item-marker--critical')).toContain('--marker-text: var(--color-on-critical)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-fill: var(--color-error-surface)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-color: var(--color-error)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-text: var(--color-error-text)')
    expect(declarations('.timeline-item-marker__dot:empty')).not.toMatch(/background:/)
  })

  it('アラーム帯と重大行の左線に図形用のトークンを使う', () => {
    expect(declarations('.timeline-alarm-lane__segment--red')).toContain('--lane-color: var(--color-critical-figure)')
    expect(declarations('.timeline-alarm-lane__segment--yellow')).toContain('--lane-color: var(--color-warning-figure)')
    expect(declarations('.timeline-row--critical')).toContain('border-left-color: var(--color-critical-figure)')
    expect(declarations('.timeline-row--error')).toContain('border-left-color: var(--color-error)')
    expect(declarations('.timeline-row--warning')).toContain('border-left-color: var(--color-warning-text)')
  })

  it('1 列では強調帯を固定操作の下に表示し、行のスクロール余白に帯の高さを足す', () => {
    const banner = declarations('.timeline-items__highlight[data-active]')
    expect(banner).toContain('position: sticky')
    expect(banner).toMatch(/top:\s*var\(--timeline-bars-height\)/)
    const barsHeight = declarations('.timeline-panel').match(/--timeline-bars-height:\s*([^;]+)/)?.[1]
    expect(barsHeight).toContain('--timeline-tabs-height')
    expect(barsHeight).toContain('--timeline-header-height')
    expect(banner).toContain('background: var(--color-background-elevated)')
    expect(declarations('.timeline-row')).toContain('--timeline-row-scroll-offset: var(--timeline-highlight-height, 0px)')
    expect(css).toContain('.timeline-panel .timeline-row,\n.timeline-panel :is([tabindex], button,')
    expect(declarations('.timeline-panel :is([tabindex], button, a[href], input, select, summary, textarea, details):not(.timeline-investigation-header *)'))
      .toContain('+ var(--timeline-row-scroll-offset, 0px)')
  })

  it('強調行を本文色の破線で囲い、重大度の色や背景を上書きしない', () => {
    const highlight = declarations('.timeline-row--highlighted')
    expect(highlight).toContain('outline: 2px dashed var(--color-text-primary)')
    expect(highlight).not.toMatch(/background|border-left/)
    expect(css).not.toMatch(/,\s*\.timeline-row--highlighted\s*\{/)
  })

  it('警告は淡い地に警告の縁と文字を使う（明るいテーマでは塗りと文字が同じ色になるので、塗りに数字を載せない）', () => {
    expect(declarations('.timeline-item-marker--warning')).toContain('--marker-fill: var(--color-warning-surface)')
    expect(declarations('.timeline-item-marker--warning')).toContain('--marker-color: var(--color-warning-fill)')
    expect(declarations('.timeline-item-marker--warning')).toContain('--marker-text: var(--color-warning-text)')
    expect(declarations('.timeline-item-marker--warning')).not.toContain('--marker-color: var(--color-warning-text)')
  })

  it.each([
    ['2026-03-22T00:42:00Z', '起点の近くの'],
    [null, '起点が無いときの優先順（重大度の高い順など）で選んだ'],
  ])('リストの打ち切り理由を応答の起点（%s）に合わせて出す', (anchorUtc, reason) => {
    render(<TimelineItemMarkers {...props} anchorUtc={anchorUtc} truncatedItemCount={42} />)
    expect(screen.getByText(`出来事の一覧は${reason} 42 件だけを表示しているため、マーカーもその分だけです`)).toBeInTheDocument()
  })

  it('印が無く打ち切りの注記だけのときは、押す操作の説明を出さない', () => {
    render(<TimelineItemMarkers {...props} items={[]} sortedItems={[]} truncatedItemCount={42} />)
    const region = within(screen.getByRole('region', { name: '重要な出来事と構成変更' }))
    expect(region.getByText(/マーカーもその分だけです/)).toBeInTheDocument()
    expect(region.queryByText(/どの時間帯にあるかを示します/)).not.toBeInTheDocument()
  })

  it('打ち切り注記は打ち切られたときだけ出し、前の結果の説明を残さない', () => {
    const { container, rerender } = render(<TimelineItemMarkers {...props} truncatedItemCount={42} />)
    fireEvent.mouseEnter(screen.getByRole('button', { name: /^イベント 2 件/ }))
    expect(tooltip(container)).toHaveTextContent('再接続に失敗した')

    rerender(<TimelineItemMarkers {...props} items={[older]} sortedItems={[older]} />)
    expect(screen.queryByText(/マーカーもその分だけです/)).not.toBeInTheDocument()
    expect(tooltip(container)).toBeNull()
  })
})
