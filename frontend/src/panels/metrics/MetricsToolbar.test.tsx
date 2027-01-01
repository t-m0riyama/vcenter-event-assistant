import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { publishTimelineConditionShare } from '../../hooks/timelineConditionShare'
import type { MetricTargetChoice } from '../../metrics/metricTarget'
import { MetricsToolbar } from './MetricsToolbar'

function renderToolbar(
  metricKeys: string[],
  metricKey: string,
  setMetricKey = vi.fn(),
  onUseTimelineCondition = vi.fn(() => ({ copied: [], notCopied: [] })),
  target: {
    choice?: MetricTargetChoice
    selected?: { moid: string; name: string } | null
    onSelect?: (moid: string) => void
  } = {},
) {
  render(
    <MetricsToolbar
      vcenters={[]}
      vcenterId=""
      setVcenterId={vi.fn()}
      targetChoice={target.choice ?? { status: 'needs-vcenter', options: [] }}
      selectedTarget={target.selected ?? null}
      onSelectTarget={target.onSelect ?? vi.fn()}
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
      onUseTimelineCondition={onUseTimelineCondition}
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

  it('データストアの遅延は「その他」ではなく「データストア」に、日本語の名前で並べる（Issue #563）', () => {
    renderToolbar(['datastore.latency.read_ms', 'datastore.latency.write_ms'], 'datastore.latency.read_ms')
    expect(screen.queryByRole('group', { name: 'その他' })).not.toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'データストア' })).getAllByRole('option').map((o) => o.textContent)).toEqual([
      '読み取りの遅延（ms）— datastore.latency.read_ms', '書き込みの遅延（ms）— datastore.latency.write_ms',
    ])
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

describe('MetricsToolbar の「タイムラインの条件を使う」（Issue #549）', () => {
  it('タイムラインを読み込んでいなければ押せない。読み込み済みなら押すと条件を渡し、写した項目を知らせる', () => {
    const onUse = vi.fn(() => ({ copied: ['期間', 'vCenter', '対象'], notCopied: [], notes: ['指標は今のまま'] }))
    renderToolbar(['host.cpu.usage_pct'], 'host.cpu.usage_pct', vi.fn(), onUse)
    const button = screen.getByRole('button', { name: 'タイムラインの条件を使う' })
    expect(button).toBeDisabled()
    const condition = {
      from: '2026-12-08T01:00:00.000Z', to: '2026-12-08T01:30:00.000Z', vcenterId: 'vc', entity: 'esx', entityMoid: 'host-1', anchor: null,
    }
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    fireEvent.click(screen.getByRole('button', { name: 'タイムラインの条件を使う' }))
    expect(onUse).toHaveBeenCalledWith(condition)
    expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent(
      '写した: 期間・vCenter・対象。指標は今のまま。',
    )
  })
})

describe('MetricsToolbar の対象の欄（Issue #548）', () => {
  it.each([
    ['vCenter が「すべて」', { status: 'needs-vcenter', options: [] }, 'vCenter を選ぶと選べます'],
    ['VM・ホスト以外の指標', { status: 'unsupported-metric', options: [] }, 'この指標では選べません'],
  ] as const)('%sなら選べず、理由を選択肢の文で示す。キーボードで届くよう disabled にはせず aria-disabled にする', (_, choice, reason) => {
    const onSelect = vi.fn()
    renderToolbar(['host.cpu.usage_pct'], 'host.cpu.usage_pct', vi.fn(), undefined, { choice, onSelect })
    const select = screen.getByRole('combobox', { name: '対象' })
    expect(select).not.toBeDisabled()
    expect(select).toHaveAttribute('aria-disabled', 'true')
    select.focus()
    expect(select).toHaveFocus()
    // 選択肢は理由の 1 つだけ（値は空）なので、選んでも何も起きない
    expect(within(select).getAllByRole('option').map((o) => [o.textContent, (o as HTMLOptionElement).value])).toEqual([[reason, '']])
    fireEvent.change(select, { target: { value: '' } })
    expect(onSelect).not.toHaveBeenCalled()
  })

  it('候補が表示の上限で切れているときは、末尾に選べない一言を添える', () => {
    renderToolbar(['host.cpu.usage_pct'], 'host.cpu.usage_pct', vi.fn(), undefined, {
      choice: { status: 'ready', options: [{ moid: 'host-1', name: 'esx' }], partial: true },
    })
    const select = screen.getByRole('combobox', { name: '対象' })
    const options = within(select).getAllByRole('option') as HTMLOptionElement[]
    expect(options.map((o) => o.textContent)).toEqual(['すべて', 'esx（host-1）', '候補は一部です（期間を絞ると増えます）'])
    expect(options.at(-1)).toBeDisabled()
  })

  it('候補が切れていなければ、一言を添えない', () => {
    renderToolbar(['host.cpu.usage_pct'], 'host.cpu.usage_pct', vi.fn(), undefined, {
      choice: { status: 'ready', options: [{ moid: 'host-1', name: 'esx' }] },
    })
    expect(screen.queryByRole('option', { name: /候補は一部/ })).toBeNull()
  })

  it('候補は名前と moid で見分け、選ぶと moid を渡す。「すべて」で外す', () => {
    const onSelect = vi.fn()
    renderToolbar(['host.cpu.usage_pct'], 'host.cpu.usage_pct', vi.fn(), undefined, {
      choice: { status: 'ready', options: [{ moid: 'host-1', name: 'esx' }, { moid: 'host-2', name: 'esx' }] },
      selected: { moid: 'host-2', name: 'esx' },
      onSelect,
    })
    const select = screen.getByRole('combobox', { name: '対象' })
    expect(select).toBeEnabled()
    expect(select).not.toHaveAttribute('aria-disabled')
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual(['すべて', 'esx（host-1）', 'esx（host-2）'])
    expect(select).toHaveValue('host-2')
    fireEvent.change(select, { target: { value: 'host-1' } })
    expect(onSelect).toHaveBeenLastCalledWith('host-1')
    fireEvent.change(select, { target: { value: '' } })
    expect(onSelect).toHaveBeenLastCalledWith('')
  })
})
