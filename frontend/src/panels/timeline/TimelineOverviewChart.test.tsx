import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createElement, type ComponentProps } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { ThemeProvider } from '../../theme/ThemeProvider'
import './TimelinePanel.css'

type TooltipProps = ComponentProps<(typeof import('recharts'))['Tooltip']>

const tooltipCalls: TooltipProps[] = []

vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>()
  return {
    ...actual,
    Tooltip: (props: TooltipProps) => {
      tooltipCalls.push(props)
      return createElement(actual.Tooltip, props)
    },
  }
})

// mock 後に本体を読む（ホイストされた vi.mock が先に効く）
const { TimelineOverviewChart } = await import('./TimelineOverviewChart')

const buckets = [
  {
    bucket_start_utc: '2026-03-22T00:00:00.000Z',
    event_total: 1,
    event_notable: 0,
    alert: 0,
    metric_breach: 2,
    log_error: 0,
  },
  {
    bucket_start_utc: '2026-03-22T00:20:00.000Z',
    event_total: 0,
    event_notable: 0,
    alert: 0,
    metric_breach: 1,
    log_error: 0,
  },
]

describe('TimelineOverviewChart', () => {
  it('棒・折れ線・メトリクス超過帯はそれぞれタイムライン専用の色で描く', async () => {
    const { container } = render(
      <ThemeProvider>
        <TimelineOverviewChart
          buckets={buckets.map((bucket) => ({ ...bucket, event_total: 3, event_notable: 1, alert: 1, log_error: 2 }))}
          bucketSeconds={1200}
          toUtc="2026-03-22T00:40:00.000Z"
          anchorUtc={null}
          timeZone="UTC"
          onSelectRange={vi.fn()}
        />
      </ThemeProvider>,
    )

    await waitFor(() => {
      for (const [series, label] of [
        ['other', 'その他のイベント'],
        ['notable', '要注意イベント'],
        ['alert', 'アラート'],
      ]) {
        const fill = `[fill="var(--color-timeline-${series})"]`
        expect(container.querySelector(`.recharts-bar-rectangle ${fill}`)).toBeInTheDocument()
        expect(screen.getByText(label).closest('li')?.querySelector(`.recharts-legend-icon${fill}`)).toBeInTheDocument()
      }
      expect(container.querySelector('.recharts-line-curve[stroke="var(--color-timeline-log)"]')).toBeInTheDocument()
      expect(container.querySelector('.timeline-overview__band .recharts-bar-rectangle [fill="var(--color-timeline-metric)"]')).toBeInTheDocument()
    })
  })

  it('帯の位置合わせに、左の軸の幅と、右の軸があるときだけその幅を足した右の余白を渡す', () => {
    const props = {
      bucketSeconds: 1200,
      toUtc: '2026-03-22T00:40:00.000Z',
      anchorUtc: null,
      timeZone: 'UTC',
      onSelectRange: vi.fn(),
      lanes: <p>lanes</p>,
    }
    const { rerender } = render(<ThemeProvider><TimelineOverviewChart buckets={buckets} {...props} /></ThemeProvider>)
    const wrap = () => screen.getByText('lanes').parentElement as HTMLElement
    expect(wrap().style.getPropertyValue('--timeline-plot-left')).toBe('32px')
    expect(wrap().style.getPropertyValue('--timeline-plot-right')).toBe('8px')
    rerender(<ThemeProvider><TimelineOverviewChart buckets={buckets.map((b) => ({ ...b, log_error: 3 }))} {...props} /></ThemeProvider>)
    expect(wrap().style.getPropertyValue('--timeline-plot-right')).toBe('48px')
    // 帯は押す・ドラッグする操作の外（キーボードで期間を絞る領域の外）に置く
    expect(screen.getByRole('application', { name: '件数の推移グラフ' }).contains(wrap())).toBe(false)
  })

  it('グラフと帯を一緒に横へ送り、矢印で見えない時間帯を選ぶと横スクロールする', () => {
    const onSelectRange = vi.fn()
    render(<ThemeProvider><TimelineOverviewChart buckets={buckets} bucketSeconds={1200}
      toUtc="2026-03-22T00:40:00.000Z" anchorUtc={null} timeZone="UTC"
      onSelectRange={onSelectRange} lanes={<p>アラームの帯</p>}
    /></ThemeProvider>)
    const chart = screen.getByRole('application', { name: '件数の推移グラフ' })
    const scroll = chart.closest<HTMLElement>('.timeline-overview__scroll')!
    expect(scroll).toContainElement(screen.getByText('アラームの帯'))
    Object.defineProperties(scroll, { clientWidth: { value: 390 }, scrollWidth: { value: 640 } })
    chart.focus()
    fireEvent.keyDown(chart, { key: 'End' })
    expect(scroll.scrollLeft).toBe(250)
    fireEvent.keyDown(chart, { key: 'Home' })
    expect(scroll.scrollLeft).toBe(0)
    fireEvent.keyDown(chart, { key: 'Enter' })
    expect(onSelectRange).toHaveBeenCalledExactlyOnceWith({ from: buckets[0].bucket_start_utc, to: buckets[1].bucket_start_utc })
  })

  it.each([1, 2])('エラーログの最後の時間帯を End・ArrowRight で選ぶと右軸まで表示する（時間帯 %s 件）', (count) => {
    render(<ThemeProvider><TimelineOverviewChart buckets={buckets.slice(0, count).map((bucket) => ({ ...bucket, log_error: 3 }))}
      bucketSeconds={1200} toUtc="2026-03-22T00:40:00.000Z" anchorUtc={null} timeZone="UTC" onSelectRange={vi.fn()}
    /></ThemeProvider>)
    const chart = screen.getByRole('application', { name: '件数の推移グラフ' })
    const scroll = chart.closest<HTMLElement>('.timeline-overview__scroll')!
    Object.defineProperties(scroll, { clientWidth: { value: 390 }, scrollWidth: { value: 640 } })
    fireEvent.keyDown(chart, { key: 'End' })
    expect(scroll.scrollLeft).toBe(250)
    fireEvent.keyDown(chart, { key: 'Home' })
    expect(scroll.scrollLeft).toBe(0)
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    expect(scroll.scrollLeft).toBe(250)
    fireEvent.keyDown(chart, { key: 'ArrowLeft' })
    expect(scroll.scrollLeft).toBe(0)
  })


  it('メトリクス超過帯のツールチップは上寄せ設定とクラスを持つ', async () => {
    tooltipCalls.length = 0
    render(
      <ThemeProvider>
        <TimelineOverviewChart
          buckets={buckets}
          bucketSeconds={1200}
          toUtc="2026-03-22T00:40:00.000Z"
          anchorUtc={null}
          timeZone="Asia/Tokyo"
          onSelectRange={vi.fn()}
        />
      </ThemeProvider>,
    )
    await screen.findByRole('application', { name: '件数の推移グラフ' })

    const bandTooltip = tooltipCalls.find((p) => p.position?.y === 0)
    expect(bandTooltip).toMatchObject({ position: { y: 0 } })
    // 左右端では Recharts の境界内寄せを残す（allowEscapeViewBox.x は付けない）
    expect(bandTooltip?.allowEscapeViewBox).toBeUndefined()
    expect(bandTooltip?.wrapperStyle?.transform).toBeUndefined()

    const mainTooltip = tooltipCalls.find((p) => p.position?.y !== 0)
    // メイン側は帯用の上寄せ props を持たない
    expect(mainTooltip?.position).toBeUndefined()

    const band = document.querySelector('.timeline-overview__band')
    expect(band).toBeTruthy()
    const surface = band!.querySelector('.recharts-surface')
    expect(surface).toBeTruthy()
    fireEvent.mouseMove(surface!, { clientX: 120, clientY: 12 })
    await waitFor(() => {
      expect(document.querySelector('.timeline-overview__tooltip--band')).toBeInTheDocument()
    })
    const tip = document.querySelector('.timeline-overview__tooltip--band') as HTMLElement
    expect(getComputedStyle(tip).transform).not.toBe('none')
  })
})
