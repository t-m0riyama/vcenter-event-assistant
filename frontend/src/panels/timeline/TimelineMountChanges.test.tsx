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

function mount(datastore: string, overrides: Record<string, unknown> = {}) {
  return {
    host_moid: 'host-1', host_name: 'esx-1', datastore_moid: datastore, datastore_name: datastore,
    datastore_type: 'NFS', mounted: true, accessible: true, inaccessible_reason: null,
    verified_at: to, carried_over: false, ...overrides,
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

function details() {
  return screen.getByText(/^マウントの変化/, { selector: 'summary' }).closest('details')!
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
    // 届かないまま理由だけが変わったときは、前と今の理由を vSphere の値のまま出す。
    [bad, { ...bad, inaccessible_reason: 'PermanentDeviceLoss' }, '届かないまま理由が変わった（AllPathsDown_Start → PermanentDeviceLoss）'],
    [{ ...bad, inaccessible_reason: null }, bad, '届かないまま理由が変わった（不明 → AllPathsDown_Start）'],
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
  it('開いたときだけ読み、ホストが起点ならデータストアの名前と変化を出す。開き直したら読み直す', async () => {
    const fetch = show({
      ...response,
      changes: [change(2, { old_value: bad, new_value: ok }), change(1)],
      changes_total: 2,
    })
    expect(details()).not.toHaveAttribute('open')
    expect(fetch).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('マウントの変化'))
    const items = await within(details()).findAllByRole('listitem')
    expect(fetch).toHaveBeenCalledTimes(1)
    const url = new URL(fetch.mock.calls[0][0], 'http://localhost')
    expect(url.pathname).toBe('/api/inventory/storage/mounts')
    expect(Object.fromEntries(url.searchParams)).toEqual({ vcenter_id: vcenterId, host_moid: 'host-1', from, to })
    expect(items.map((item) => item.textContent)).toEqual([
      `${formatIsoInTimeZone(at, timeZone)}\u3000nfs-a: 届くようになった`,
      `${formatIsoInTimeZone(at, timeZone)}\u3000nfs-a: 届かなくなった（AllPathsDown_Start）`,
    ])
    expect(within(details()).getByText('マウントの変化（2 件）')).toBeInTheDocument()
    // 閉じて開き直したら読み直す。
    fireEvent.click(within(details()).getByText('マウントの変化（2 件）'))
    fireEvent.click(within(details()).getByText('マウントの変化（2 件）'))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(details().textContent).not.toMatch(/パス/)
  })

  it('データストアが起点ならホストの名前を出し、上限を超えた分は件数で出す', async () => {
    const changes = Array.from({ length: 60 }, (_, index) => change(index + 1))
    const fetch = show({ ...response, changes, changes_total: 230 }, 'Datastore', 'datastore-1')
    fireEvent.click(screen.getByText('マウントの変化'))
    const items = await within(details()).findAllByRole('listitem')
    expect(Object.fromEntries(new URL(fetch.mock.calls[0][0], 'http://localhost').searchParams))
      .toEqual({ vcenter_id: vcenterId, datastore_moid: 'datastore-1', from, to })
    expect(items).toHaveLength(51)
    expect(items[0]).toHaveTextContent('esx-1: 届かなくなった')
    expect(items[50]).toHaveTextContent('ほか 180 件')
    expect(within(details()).getByText('マウントの変化（230 件）')).toBeInTheDocument()
  })

  const failing = { last_success_at: from, last_failure_at: to }
  const since = '2026-03-22T00:20:00Z'
  it.each([
    // 変化が無いときは、状態ごとに事実どおりに出す。
    [{ status: 'disabled', changes: [], changes_total: 0 }, ['マウントの記録は無効です。']],
    [{ status: 'not_recorded', first_success_at: null, recorded_since: null, changes: [], changes_total: 0 },
      ['マウントはまだ記録していません。', '記録された変化はありません。']],
    [{ changes: [], changes_total: 0 }, ['この期間に記録された変化はありません。']],
    [{ changes: [], changes_total: 0, recorded_since: since },
      [`この期間に記録された変化はありません（記録は ${formatIsoInTimeZone(since, timeZone)} から）。`]],
    [{ ...failing, changes: [], changes_total: 0 }, [
      `マウントの記録は失敗が続いています（最後の成功 ${formatIsoInTimeZone(from, timeZone)}）。その後の変化は反映していません。`,
      'この期間に記録された変化はありません。',
    ]],
  ])('変化が 0 件のときの説明（%o）', async (overrides, messages) => {
    show({ ...response, ...overrides })
    fireEvent.click(screen.getByText('マウントの変化'))
    for (const message of messages) expect(await screen.findByText(message)).toBeInTheDocument()
  })

  it.each([
    [{ status: 'disabled' }, 'マウントの記録は無効です。無効にする前に記録した変化を出しています。'],
    [failing, `マウントの記録は失敗が続いています（最後の成功 ${formatIsoInTimeZone(from, timeZone)}）。その後の変化は反映していません。`],
  ])('記録が無効・止まっていても、保存済みの変化を隠さず注記を添える（%o）', async (overrides, note) => {
    show({ ...response, ...overrides })
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await screen.findByText(note)).toBeInTheDocument()
    expect(within(details()).getByRole('listitem')).toHaveTextContent('nfs-a: 届かなくなった（AllPathsDown_Start）')
  })

  it('いまの状態で届かないマウントの件数を添え、0 件なら出さない', async () => {
    show({
      ...response,
      mounts: [mount('datastore-1', { accessible: false }), mount('datastore-2', { accessible: false }),
        mount('datastore-3'), mount('datastore-4', { mounted: false, accessible: false })],
      mounts_total: 4,
    })
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await screen.findByText('最新の記録で届かないマウント: 2 件（表示中の期間ではなく、いまの状態）')).toBeInTheDocument()
  })

  it('届かないマウントが 0 件なら件数を出さない', async () => {
    show({ ...response, mounts: [mount('datastore-1')], mounts_total: 1 })
    fireEvent.click(screen.getByText('マウントの変化'))
    await within(details()).findAllByRole('listitem')
    expect(screen.queryByText(/届かないマウント:/)).not.toBeInTheDocument()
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
    // 読み込み中は容器に aria-busy を付ける。件数は今の期間の結果が届くまで出さない。
    expect(details().querySelector('[aria-busy="true"]')).not.toBeNull()
    expect(screen.getByText('マウントの変化')).toBeInTheDocument()
    await act(async () => resolves[1](jsonResponse({ ...response, changes: [change(3, { old_value: bad, new_value: ok })] })))
    expect(await screen.findByText(/届くようになった/)).toBeInTheDocument()
    expect(screen.queryByText(/届かなくなった/)).not.toBeInTheDocument()
    expect(details().querySelector('[aria-busy="true"]')).toBeNull()
  })

  it('閉じている間に期間が進んだら、見出しに前の期間の件数を出さない', async () => {
    const fetch = vi.fn(async () => jsonResponse(response))
    vi.stubGlobal('fetch', fetch)
    // 自動更新（keepPrevious）で期間だけが進む場合。
    const props = { vcenterId, entityMoid: 'host-1', entityType: 'HostSystem', timeZone, keepPrevious: true }
    const view = render(<TimelineMountChanges {...props} from={from} to={to} />)
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await screen.findByText('マウントの変化（1 件）')).toBeInTheDocument()
    fireEvent.click(screen.getByText('マウントの変化（1 件）'))
    view.rerender(<TimelineMountChanges {...props} from={to} to="2026-03-22T02:00:00Z" />)
    expect(screen.getByText('マウントの変化')).toBeInTheDocument()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('読み込めないときは alert と再試行を出し、再試行で読み直す', async () => {
    let fail = true
    const fetch = vi.fn(async () => (fail ? jsonResponse({ detail: 'x' }, 500) : jsonResponse(response)))
    vi.stubGlobal('fetch', fetch)
    render(<TimelineMountChanges vcenterId={vcenterId} entityMoid="host-1" entityType="HostSystem" from={from} to={to} timeZone={timeZone} />)
    fireEvent.click(screen.getByText('マウントの変化'))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('マウントの変化を取得できませんでした。')
    fail = false
    fireEvent.click(within(alert).getByRole('button', { name: 'マウントの変化を再試行' }))
    expect(await within(details()).findByRole('listitem')).toHaveTextContent('届かなくなった')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('失敗した後に閉じて開き直しても読み直す', async () => {
    let fail = true
    const fetch = vi.fn(async () => (fail ? jsonResponse({ detail: 'x' }, 500) : jsonResponse(response)))
    vi.stubGlobal('fetch', fetch)
    render(<TimelineMountChanges vcenterId={vcenterId} entityMoid="host-1" entityType="HostSystem" from={from} to={to} timeZone={timeZone} />)
    fireEvent.click(screen.getByText('マウントの変化'))
    await screen.findByRole('alert')
    fail = false
    fireEvent.click(screen.getByText('マウントの変化'))
    fireEvent.click(screen.getByText('マウントの変化'))
    expect(await within(details()).findByRole('listitem')).toHaveTextContent('届かなくなった')
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('ホストとデータストア以外では出さない', () => {
    show(response, 'VirtualMachine', 'vm-1')
    expect(screen.queryByText('マウントの変化')).not.toBeInTheDocument()
  })
})
