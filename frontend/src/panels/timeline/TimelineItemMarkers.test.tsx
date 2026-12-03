import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen } from '@testing-library/react'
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
const props = {
  items: [older, latest, { ...older, id: 'event:3', timestamp_utc: '2026-03-22T00:31:00Z', level: 'error' as const }],
  buckets,
  bucketSeconds: 600,
  toUtc: '2026-03-22T00:55:00Z',
  timeZone: 'Asia/Kolkata',
  anchorUtc: null,
  truncatedItemCount: null,
  truncatedConfigChangeCount: null,
  onReveal: vi.fn(),
}

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'TimelinePanel.css'), 'utf8')
const declarations = (selector: string) => css.split(`\n${selector} {`)[1]?.split('}')[0] ?? ''

describe('TimelineItemMarkers', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('時間帯の中央に印を置き、複数のときだけ件数を添え、説明に表示タイムゾーンと切り詰めた終端を使う', () => {
    const { container } = render(<TimelineItemMarkers {...props} />)
    const single = screen.getByRole('button', { name: /^イベント 1 件（エラー）/ })
    const group = screen.getByRole('button', {
      name: /^イベント 2 件（重大 1 件・エラー 1 件）、.*0?6:20:00.* ～ .*0?6:25:00.*、最新: 再接続に失敗した。押すと時系列リストのこの行へ移動します$/,
    })
    expect(parseFloat(single.style.left)).toBeCloseTo(16.667)
    expect(parseFloat(group.style.left)).toBeCloseTo(83.333)
    expect(single).toHaveTextContent(/^$/)
    expect(group).toHaveTextContent(/^2$/)
    expect(single).toHaveClass('timeline-item-marker--error')
    expect(group).toHaveClass('timeline-item-marker--critical')

    const detail = container.querySelector('.timeline-item-markers__detail')!
    expect(detail).toHaveAttribute('aria-hidden', 'true')
    expect(detail).not.toHaveAttribute('role')
    expect(detail).not.toHaveAttribute('aria-live')
    expect(detail).toBeEmptyDOMElement()
    fireEvent.mouseEnter(single)
    expect(detail).toHaveTextContent(single.getAttribute('aria-label')!)
    fireEvent.mouseLeave(screen.getByRole('list'))
    expect(detail).toBeEmptyDOMElement()
    act(() => group.focus())
    expect(detail).toHaveTextContent(group.getAttribute('aria-label')!)
    act(() => group.blur())
    expect(detail).toBeEmptyDOMElement()
    act(() => group.focus())
    fireEvent.click(group)
    act(() => group.blur())
    expect(detail).toHaveTextContent(group.getAttribute('aria-label')!)
    expect(props.onReveal).toHaveBeenCalledExactlyOnceWith('event:2')
  })

  it('幅を測れないときは 640px を使い、実測後に全行を同じ区切りで集約して最新の項目に移動する', () => {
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
    const onReveal = vi.fn()
    const items: TimelineViewItem[] = [
      { ...older, id: 'earliest', timestamp_utc: at(1) },
      { ...latest, id: 'latest', timestamp_utc: at(9), count: 2 },
      { ...latest, id: 'middle', timestamp_utc: at(5), count: 2 },
      { ...latest, id: 'alert', timestamp_utc: at(5), kind: 'alert', count: 1234 },
    ]
    const { container } = render(
      <TimelineItemMarkers {...props} items={items} buckets={denseGrid} bucketSeconds={1} toUtc={at(120)} onReveal={onReveal} />,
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
      name: /^イベント 5 件（重大 1 件・エラー 4 件）、.*0?6:00:00.* ～ .*0?6:00:12.*最新: 再接続に失敗した/,
    })
    const alert = screen.getByRole('button', { name: /^通知 1234 件（エラー 1234 件）/ })
    expect(merged.style.left).toBe('5%')
    expect(alert.style.left).toBe('5%')
    expect(merged.style.width).toBe('10%')
    expect(alert.style.width).toBe('10%')
    expect(alert).toHaveTextContent(/^1234$/)
    expect(alert.firstElementChild).toHaveStyle({ fontSize: '8px' })
    expect(declarations('.timeline-item-marker')).toContain('min-width: 24px')
    expect(declarations('.timeline-item-marker')).not.toMatch(/max-width:/)
    fireEvent.click(merged)
    expect(onReveal).toHaveBeenCalledExactlyOnceWith('latest')
  })

  it('行ごとに Tab の停止位置を一つに絞り、左右・Home・End で移動する', () => {
    render(<TimelineItemMarkers {...props} items={[
      ...props.items,
      { ...latest, id: 'event:4', timestamp_utc: '2026-03-22T00:42:00Z' },
      { ...latest, id: 'alert:1', kind: 'alert' },
    ]} />)
    const [first, middle, last] = screen.getAllByRole('button', { name: /^イベント/ })
    const alert = screen.getByRole('button', { name: /^通知/ })
    const tabStops = () => [first, middle, last, alert].filter((button) => button.tabIndex === 0)
    expect(tabStops()).toEqual([first, alert])
    act(() => first.focus())
    for (const [key, from, to] of [
      ['ArrowRight', first, middle], ['End', middle, last], ['ArrowLeft', last, middle], ['Home', middle, first],
      ['ArrowLeft', first, first],
    ] as const) {
      fireEvent.keyDown(from, { key })
      expect(to).toHaveFocus()
      expect(tabStops()).toEqual([to, alert])
    }
  })

  it('重大を塗りつぶし、エラーは淡い地にエラー色の縁と文字を使う', () => {
    expect(declarations('.timeline-item-marker--critical')).toContain('--marker-fill: var(--color-critical)')
    expect(declarations('.timeline-item-marker--critical')).toContain('--marker-text: var(--color-on-critical)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-fill: var(--color-error-surface)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-color: var(--color-error)')
    expect(declarations('.timeline-item-marker--error')).toContain('--marker-text: var(--color-error)')
    expect(declarations('.timeline-item-marker__dot:empty')).not.toMatch(/background:/)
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
    expect(screen.getByText(`時系列リストは${reason} 42 件だけを表示しているため、印もその分だけです`)).toBeInTheDocument()
  })

  it('打ち切り注記は打ち切られたときだけ出し、前の結果の説明を残さない', () => {
    const { container, rerender } = render(<TimelineItemMarkers {...props} truncatedItemCount={42} />)
    const detail = container.querySelector('.timeline-item-markers__detail')!
    fireEvent.mouseEnter(screen.getByRole('button', { name: /^イベント 2 件/ }))
    expect(detail).toHaveTextContent('再接続に失敗した')

    rerender(<TimelineItemMarkers {...props} items={[older]} />)
    expect(screen.queryByText(/印もその分だけです/)).not.toBeInTheDocument()
    expect(detail).toBeEmptyDOMElement()
  })
})
