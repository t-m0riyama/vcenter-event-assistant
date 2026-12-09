import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { TimelineMountChanges } from './TimelineMountChanges'
import { mountChangeText } from './mountChangeText'

const from = '2026-03-22T00:00:00Z'
const to = '2026-03-22T01:00:00Z'
const at = '2026-03-22T00:30:00Z'
const timeZone = 'UTC'
const vcenterId = '11111111-1111-4111-8111-111111111111'
const ok = { mounted: true, accessible: true, inaccessible_reason: null, datastore_type: 'NFS' }
const bad = { ...ok, accessible: false, inaccessible_reason: 'AllPathsDown_Start' }

function change(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id, host_moid: 'host-1', host_name: 'esx-1', datastore_moid: 'datastore-1', datastore_name: 'nfs-a',
    kind: 'change', old_value: ok, new_value: bad, truncated: false,
    changed_after: from, observed_at: at, ...overrides,
  }
}

const response = {
  status: 'ok', first_success_at: from, last_started_at: to, last_success_at: to, last_failure_at: null,
  last_error: null, last_warning: null, last_warning_at: null, recorded_since: from,
  target: { moid: 'host-1', entity_type: 'HostSystem', name: 'esx-1' },
  mounts: [], mounts_total: 0, changes: [change(1)], changes_total: 1,
}

function show(body: Record<string, unknown>, entityType = 'HostSystem', moid = 'host-1') {
  const fetch = vi.fn<(url: string) => Promise<Response>>(async () => jsonResponse(body))
  vi.stubGlobal('fetch', fetch)
  render(<TimelineMountChanges vcenterId={vcenterId} entityMoid={moid} entityType={entityType} from={from} to={to} timeZone={timeZone} />)
  return fetch
}

afterEach(() => vi.unstubAllGlobals())

describe('mountChangeText', () => {
  it.each([
    [ok, bad, '届かなくなった（AllPathsDown_Start）'],
    [ok, { ...bad, inaccessible_reason: null }, '届かなくなった'],
    [bad, ok, '届くようになった'],
    [ok, { ...ok, mounted: false }, 'マウントが外れた'],
    [{ ...ok, mounted: false }, ok, 'マウントされた'],
    [ok, { ...ok, datastore_type: 'NFS41' }, 'マウントの状態が変わった'],
  ])('変化の文（%o → %o）', (old_value, new_value, text) => {
    expect(mountChangeText(change(1, { old_value, new_value }))).toBe(text)
  })

  it('記録が無くなった・まとめて無くなった・切り詰めた値', () => {
    expect(mountChangeText(change(1, { kind: 'removed', new_value: null }))).toBe('マウントの記録が無くなった')
    expect(mountChangeText(change(1, { kind: 'summary', old_value: null, new_value: { removed: 40 } })))
      .toBe('マウントの記録が 40 件まとめて無くなった')
    expect(mountChangeText(change(1, { truncated: true, old_value: null, new_value: null })))
      .toBe('マウントの状態が変わった')
  })
})

describe('TimelineMountChanges', () => {
  it('開いたときだけ読み、ホストが起点ならデータストアの名前と変化を出す', async () => {
    const fetch = show({
      ...response,
      changes: [change(2, { old_value: bad, new_value: ok }), change(1)],
      changes_total: 2,
    })
    const details = screen.getByText('マウントの変化').closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(fetch).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('マウントの変化'))
    const items = await within(details).findAllByRole('listitem')
    expect(fetch).toHaveBeenCalledTimes(1)
    const url = new URL(fetch.mock.calls[0][0], 'http://localhost')
    expect(url.pathname).toBe('/api/inventory/storage/mounts')
    expect(Object.fromEntries(url.searchParams)).toEqual({ vcenter_id: vcenterId, host_moid: 'host-1', from, to })
    expect(items.map((item) => item.textContent)).toEqual([
      `${formatIsoInTimeZone(at, timeZone)}\u3000nfs-a: 届くようになった`,
      `${formatIsoInTimeZone(at, timeZone)}\u3000nfs-a: 届かなくなった（AllPathsDown_Start）`,
    ])
    expect(within(details).getByText('マウントの変化（2 件）')).toBeInTheDocument()
    // 閉じて開き直しても読み直さない。
    fireEvent.click(within(details).getByText('マウントの変化（2 件）'))
    fireEvent.click(within(details).getByText('マウントの変化（2 件）'))
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(details.textContent).not.toMatch(/パス/)
  })

  it('データストアが起点ならホストの名前を出し、上限を超えた分は件数で出す', async () => {
    const changes = Array.from({ length: 60 }, (_, index) => change(index + 1))
    const fetch = show({ ...response, changes, changes_total: 230 }, 'Datastore', 'datastore-1')
    const details = screen.getByText('マウントの変化').closest('details')!
    fireEvent.click(screen.getByText('マウントの変化'))
    const items = await within(details).findAllByRole('listitem')
    expect(Object.fromEntries(new URL(fetch.mock.calls[0][0], 'http://localhost').searchParams))
      .toEqual({ vcenter_id: vcenterId, datastore_moid: 'datastore-1', from, to })
    expect(items).toHaveLength(51)
    expect(items[0]).toHaveTextContent('esx-1: 届かなくなった')
    expect(items[50]).toHaveTextContent('ほか 180 件')
    expect(within(details).getByText('マウントの変化（230 件）')).toBeInTheDocument()
  })

  it.each([
    [{ status: 'disabled' }, 'マウントの記録は無効です。'],
    [{ status: 'not_recorded', first_success_at: null, recorded_since: null }, 'マウントはまだ記録していません。'],
    [{ changes: [], changes_total: 0 }, '記録された変化はありません。'],
    [{ changes: [], changes_total: 0, recorded_since: '2026-03-22T00:20:00Z' },
      `記録された変化はありません（記録は ${formatIsoInTimeZone('2026-03-22T00:20:00Z', timeZone)} から）。`],
  ])('記録の状態を説明する（%o）', async (overrides, message) => {
    show({ ...response, ...overrides })
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await screen.findByText(message)).toBeInTheDocument()
  })

  it.each([true, false])('期間が進んだら開いたまま読み直し、自動更新の間は前の結果を出し続ける（%s）', async (keepPrevious) => {
    const resolves: ((response: Response) => void)[] = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => resolves.push(resolve))))
    const props = { vcenterId, entityMoid: 'host-1', entityType: 'HostSystem', timeZone }
    const view = render(<TimelineMountChanges {...props} from={from} to={to} keepPrevious={keepPrevious} />)
    fireEvent.click(screen.getByText('マウントの変化'))
    await waitFor(() => expect(resolves).toHaveLength(1))
    await act(async () => resolves[0](jsonResponse(response)))
    expect(await screen.findByText(/届かなくなった/)).toBeInTheDocument()

    const later = '2026-03-22T02:00:00Z'
    view.rerender(<TimelineMountChanges {...props} from={to} to={later} keepPrevious={keepPrevious} />)
    await waitFor(() => expect(resolves).toHaveLength(2))
    expect(Boolean(screen.queryByText(/届かなくなった/))).toBe(keepPrevious)
    expect(Boolean(screen.queryByText('マウントの変化を読み込み中…'))).toBe(!keepPrevious)
    await act(async () => resolves[1](jsonResponse({ ...response, changes: [change(3, { old_value: bad, new_value: ok })] })))
    expect(await screen.findByText(/届くようになった/)).toBeInTheDocument()
    expect(screen.queryByText(/届かなくなった/)).not.toBeInTheDocument()
  })

  it('読み込めないときは説明を出す', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({ detail: 'x' }, 500)))
    render(<TimelineMountChanges vcenterId={vcenterId} entityMoid="host-1" entityType="HostSystem" from={from} to={to} timeZone={timeZone} />)
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await screen.findByText('マウントの変化を読み込めませんでした。')).toBeInTheDocument()
  })

  it('ホストとデータストア以外では出さない', () => {
    show(response, 'VirtualMachine', 'vm-1')
    expect(screen.queryByText('マウントの変化')).not.toBeInTheDocument()
  })
})
