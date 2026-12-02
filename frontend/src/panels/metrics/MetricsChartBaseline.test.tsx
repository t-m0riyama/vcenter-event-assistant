import { cloneElement, createRef, type ReactElement } from 'react'
import { render } from '@testing-library/react'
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

function renderChart(baselineWeeks: number | null, hidden = new Set<string>()) {
  return render(
    <TimeZoneProvider>
    <MetricsChart
      chartResetKey="k"
      timeZone="UTC"
      metricKey="host.cpu_usage_pct"
      chartWrapRef={createRef<HTMLDivElement>()}
      chartColors={chartColors}
      metricsChartMargin={{ top: 10, right: 10, left: 10 }}
      chartModel={model}
      chartData={rows}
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
      showEventLine={false}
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
