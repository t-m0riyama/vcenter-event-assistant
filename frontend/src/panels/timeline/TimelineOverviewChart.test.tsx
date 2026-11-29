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
    await screen.findByRole('application', { name: '件数の俯瞰グラフ' })

    const bandTooltip = tooltipCalls.find((p) => p.position?.y === 0)
    expect(bandTooltip).toMatchObject({
      allowEscapeViewBox: { x: true },
      position: { y: 0 },
    })
    expect(bandTooltip?.wrapperStyle?.transform).toBeUndefined()

    const mainTooltip = tooltipCalls.find((p) => p.position?.y !== 0 && !('allowEscapeViewBox' in p && p.allowEscapeViewBox))
    // メイン側は帯用の上寄せ props を持たない
    expect(mainTooltip?.position).toBeUndefined()
    expect(mainTooltip?.allowEscapeViewBox).toBeUndefined()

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
