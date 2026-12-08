import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { parseTimelineHash } from '../../routing/timelineHash'
import { MetricsTimelineLinks } from './MetricsTimelineLinks'

const VC = '00000000-0000-4000-8000-000000000001'
const PEAK_MS = Date.parse('2026-12-08T01:05:00Z')
const PICK_MS = Date.parse('2026-12-08T01:20:00Z')

function renderLinks(props: Partial<Parameters<typeof MetricsTimelineLinks>[0]> = {}) {
  render(
    <MetricsTimelineLinks
      vcenterId={VC}
      target={{ moid: 'host-1', name: 'esx-01' }}
      peak={{ tMs: PEAK_MS, value: 91.5, seriesName: 'esx-01' }}
      pickedTimeMs={null}
      timeZone="UTC"
      formatValue={(v) => `${v}%`}
      {...props}
    />,
  )
}

const hrefOf = (name: RegExp) => parseTimelineHash(screen.getByRole('link', { name }).getAttribute('href')!)

describe('グラフの時刻からタイムラインへ（Issue #548）', () => {
  it('最大値の時刻を起点に、グラフの vCenter・対象でタイムラインを開くリンクを出す（キーボードで届く）', () => {
    renderLinks()
    const link = screen.getByRole('link', { name: /^最大値の時刻（.+）のタイムライン$/ })
    expect(link).toHaveTextContent('この時刻のタイムライン')
    expect(screen.getByRole('group', { name: 'グラフの時刻' })).toHaveTextContent('91.5%')
    const parsed = hrefOf(/^最大値の時刻/)
    expect(parsed?.issue).toBeNull()
    expect(parsed?.conditions).toMatchObject({
      anchor: '2026-12-08T01:05:00.000Z',
      vcenterId: VC,
      entity: 'esx-01',
      entityMoid: 'host-1',
      range: { mode: 'fixed', from: '2026-12-08T00:35:00.000Z', to: '2026-12-08T01:35:00.000Z' },
    })
  })

  it('グラフで選んだ時刻があれば、その時刻のリンクも出す。無ければ選び方を案内する', () => {
    renderLinks({ pickedTimeMs: PICK_MS })
    expect(hrefOf(/^選んだ時刻/)?.conditions.anchor).toBe('2026-12-08T01:20:00.000Z')
  })

  it('選んでいなければ、点を押すと選べることを案内する', () => {
    renderLinks()
    expect(screen.queryByRole('link', { name: /^選んだ時刻/ })).toBeNull()
    expect(screen.getByText(/グラフの点を押すと/)).toBeInTheDocument()
  })

  it('対象を選んでいなければ vCenter だけ、vCenter が「すべて」なら vCenter も付けない', () => {
    renderLinks({ target: null })
    expect(hrefOf(/^最大値の時刻/)?.conditions).toMatchObject({ vcenterId: VC, entity: '', entityMoid: null })
  })

  it('vCenter が「すべて」なら vCenter も付けない', () => {
    renderLinks({ target: null, vcenterId: '' })
    expect(hrefOf(/^最大値の時刻/)?.conditions).toMatchObject({ vcenterId: '', entity: '', entityMoid: null })
  })

  it('vCenter が「すべて」なら、対象が残っていても対象の名前も付けない', () => {
    renderLinks({ vcenterId: '', pickedTimeMs: PICK_MS })
    expect(hrefOf(/^最大値の時刻/)?.conditions).toMatchObject({ vcenterId: '', entity: '', entityMoid: null })
    expect(hrefOf(/^選んだ時刻/)?.conditions).toMatchObject({ vcenterId: '', entity: '', entityMoid: null })
  })

  it('点が無いときは何も出さない', () => {
    const { container } = render(
      <MetricsTimelineLinks vcenterId={VC} target={null} peak={null} pickedTimeMs={null} timeZone="UTC" formatValue={String} />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})
