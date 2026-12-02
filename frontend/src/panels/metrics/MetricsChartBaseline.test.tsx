import { cloneElement, createRef, type ReactElement } from 'react'
import { fireEvent, render, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { BuildMetricsChartModelResult, MetricChartRowHost } from '../../metrics/buildMetricsChartModel'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { MetricsChart } from './MetricsChart'

vi.mock('recharts', async () => {
  const actual = await vi.importActual<typeof import('recharts')>('recharts')
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: ReactElement<object> }) =>
      cloneElement(children, { width: 800, height: 380 }),
  }
})

class RO {
  observe() {}
  disconnect() {}
}
vi.stubGlobal('ResizeObserver', RO)

const chartColors = { grid: '#999', primary: '#08f', secondary: '#f80', axisTick: '#777', series: ['#1', '#2', '#3', '#4', '#5', '#6', '#7', '#8'] }
const rows: MetricChartRowHost[] = [
  { tMs: Date.parse('2026-01-01T00:00:00Z'), evCount: 0, m_a: 10, baselineBand: [5, 15], baselineMedian: 10 },
  { tMs: Date.parse('2026-01-01T01:00:00Z'), evCount: 0, m_a: 12, baselineBand: [5, 15], baselineMedian: 10 },
]
const model: BuildMetricsChartModelResult = {
  mode: 'host',
  rows,
  metricSeries: [{ dataKey: 'm_a', legendName: 'esxi-a', vcenterId: 'vc1', moid: 'host-1' }],
}

function renderChart(
  baselineWeeks: number | null,
  hidden = new Set<string>(),
  metricKey = 'host.cpu.usage_pct',
  chartModel = model,
  showEventLine = false,
) {
  return render(
    <TimeZoneProvider>
    <MetricsChart
      chartResetKey="k"
      timeZone="UTC"
      metricKey={metricKey}
      chartWrapRef={createRef<HTMLDivElement>()}
      chartColors={chartColors}
      metricsChartMargin={{ top: 10, right: 10, left: 10 }}
      chartModel={chartModel}
      chartData={chartModel.rows}
      hiddenSeriesDataKeys={hidden}
      onMetricsLegendClick={() => {}}
      vcenterLabelForChart="vc"
      metricsChartTitleLines={{ line1: 'a', line2: 'b' }}
      metricsChartLegendName="x"
      eventSeriesLegendName="ev"
      chartAxisTickFormatOptions={{ omitMonthDay: true }}
      formatAxisTimeLabel={(v) => String(v)}
      formatTooltipLabel={(v) => String(v)}
      formatYAxisTickMetric={(v) => String(v)}
      formatYAxisTickCount={(v) => String(v)}
      showEventLine={showEventLine}
      leftYAxisLabel={undefined}
      snapshotChartGuidelineMs={null}
      baselineWeeks={baselineWeeks}
    />
    </TimeZoneProvider>,
  )
}

describe('MetricsChart の平常の帯', () => {
  it('帯があるとき Area と中央値の凡例、帯の塗りを描く', () => {
    const { container, getByText } = renderChart(4)
    expect(getByText('平常の範囲（直近 4 週）')).toBeTruthy()
    expect(getByText('平常の中央値')).toBeTruthy()
    expect(container.querySelector('.recharts-area')).not.toBeNull()
  })
  it('帯がないとき帯の凡例は出ない', () => {
    const { queryByText } = renderChart(null)
    expect(queryByText('平常の中央値')).toBeNull()
  })
})

describe('MetricsChart の VM 系列の欠け', () => {
  const gapModel: BuildMetricsChartModelResult = {
    ...model,
    rows: [
      { tMs: 0, evCount: 0, m_a: 5 },
      { tMs: 100, evCount: 0 },
      { tMs: 200, evCount: 0, m_a: 6 },
      { tMs: 400, evCount: null, m_a: null },
      { tMs: 600, evCount: 0, m_a: 7 },
      { tMs: 800, evCount: 0, m_a: 8 },
    ],
  }

  it.each([
    ['vm.cpu.ready_pct', 2],
    ['host.cpu.ready_pct', 1],
  ])('%s の SVG パスの区間数は %d', (key, segments) => {
    const { container } = renderChart(null, new Set(), key, gapModel)
    const path = container.querySelector('.recharts-line-curve')?.getAttribute('d')
    expect(path?.match(/M/g)).toHaveLength(segments)
  })
  it('VM に点がない時刻でもイベント件数の線とツールチップを描く', () => {
    const eventModel: BuildMetricsChartModelResult = {
      ...gapModel,
      rows: [
        { tMs: 0, evCount: 2, m_a: 5 },
        { tMs: 100, evCount: 13, m_b: 9 },
        { tMs: 200, evCount: 7, m_a: 6 },
        { tMs: 400, evCount: null, m_a: null },
        { tMs: 600, evCount: 4, m_a: 7 },
      ],
      metricSeries: [...gapModel.metricSeries, { dataKey: 'm_b', legendName: 'vm-b' }],
    }
    const { container } = renderChart(null, new Set(), 'vm.cpu.ready_pct', eventModel, true)
    const countLine = container.querySelector('.recharts-line-curve[stroke="#f80"]')
    expect(countLine?.getAttribute('d')?.match(/M/g)).toHaveLength(1)

    const chart = container.querySelector('.recharts-wrapper')!
    fireEvent.focus(chart)
    fireEvent.keyDown(chart, { key: 'ArrowRight' })
    const tooltip = within(container.querySelector<HTMLElement>('.recharts-tooltip-wrapper')!)
    const count = tooltip.getByText('ev').closest('li')!
    expect(within(count).getByText('13')).toBeVisible()
    expect(tooltip.getByText('vc / vm-b')).toBeVisible()
    expect(tooltip.queryByText('vc / esxi-a')).toBeNull()
  })
})
