import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { MetricsToolbar } from './MetricsToolbar'

function renderToolbar(metricKeys: string[], metricKey: string, setMetricKey = vi.fn()) {
  render(
    <MetricsToolbar
      vcenters={[]}
      vcenterId=""
      setVcenterId={vi.fn()}
      entityFilter={null}
      onClearEntityFilter={vi.fn()}
      metricKeys={metricKeys}
      metricKey={metricKey}
      setMetricKey={setMetricKey}
      chartEventType=""
      setChartEventType={vi.fn()}
      eventTypeOptions={[]}
      loading={false}
      exportDisabled
      metricTotal={null}
      pointsCount={0}
      onReload={vi.fn()}
      onDownloadSvg={vi.fn()}
      onDownloadCsv={vi.fn()}
    />,
  )
  return setMetricKey
}

describe('MetricsToolbar のメトリクスの選択肢', () => {
  it('日本語の名前と内部の名前を併記し、対象の種類ごとに区切る', () => {
    renderToolbar(
      ['datastore.space.used_pct', 'host.cpu.ready_pct', 'plugin.custom.value', 'vm.mem.balloon_bytes'],
      'host.cpu.ready_pct',
    )
    const select = screen.getByLabelText('メトリクスキー')
    const groups = within(select).getAllByRole('group')
    expect(groups.map((g) => g.getAttribute('label'))).toEqual(['ホスト', 'VM', 'データストア', 'その他'])
    expect(within(screen.getByRole('group', { name: 'ホスト' })).getByRole('option', {
      name: 'CPU Ready（%）— host.cpu.ready_pct',
    })).toHaveProperty('selected', true)
    expect(within(screen.getByRole('group', { name: 'VM' })).getByRole('option', {
      name: 'バルーン（バイト）— vm.mem.balloon_bytes',
    })).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'データストア' })).getByRole('option', {
      name: '容量の使用率（%）— datastore.space.used_pct',
    })).toBeInTheDocument()
  })

  it('名前の対応がないキーは内部の名前のまま選べ、値は内部の名前を渡す', () => {
    const setMetricKey = renderToolbar(['host.cpu.usage_pct', 'plugin.custom.value'], 'host.cpu.usage_pct')
    const other = within(screen.getByRole('group', { name: 'その他' })).getByRole('option', { name: 'plugin.custom.value' })
    expect(other).toHaveProperty('value', 'plugin.custom.value')
    fireEvent.change(screen.getByLabelText('メトリクスキー'), { target: { value: 'plugin.custom.value' } })
    expect(setMetricKey).toHaveBeenCalledWith('plugin.custom.value')
  })

  it('キーが無いときは区切らずに案内を出す', () => {
    renderToolbar([], '')
    const select = screen.getByLabelText('メトリクスキー')
    expect(within(select).queryAllByRole('group')).toEqual([])
    expect(within(select).getByRole('option', { name: 'メトリクスキーがありません' })).toBeInTheDocument()
  })
})
