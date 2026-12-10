import { StrictMode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { inventoryImpactResponseSchema } from '../../api/schemas/inventory'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { jsonResponse } from '../../test/timelineViewFixtures'
import { TimelineImpactSection } from './TimelineImpactSection'
import { defaultImpactTime } from './timelineModel'

const from = '2026-03-22T00:00:00Z'
const at = '2026-03-22T00:10:00Z'
const to = '2026-03-22T01:00:00Z'
const timeZone = 'Asia/Tokyo'
const vcenterId = '11111111-1111-4111-8111-111111111111'
const vm = { moid: 'vm-12', entity_type: 'VirtualMachine', name: 'app' }
const host = { moid: 'host-2', entity_type: 'HostSystem', name: 'esx-02' }
const impact = {
  target: vm,
  at,
  status: 'ok',
  recorded_since: from,
  last_success_at: to,
  observed_before: from,
  observed_after: to,
  groups: [],
  changes: { items: [], total: 0 },
}

function show(overrides: Record<string, unknown> = {}) {
  vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({ ...impact, ...overrides })))
  const onFilterEntity = vi.fn()
  render(<TimelineImpactSection
    vcenterId={vcenterId} entityMoid="vm-12" period={{ from, to, defaultAt: at, anchor: null }}
    timeZone={timeZone} onFilterEntity={onFilterEntity}
  />)
  return onFilterEntity
}

afterEach(() => vi.unstubAllGlobals())

describe('defaultImpactTime', () => {
  it('起点、最初の兆候、期間の始まりの順に使う', () => {
    expect(defaultImpactTime(from, to, at)).toBe(to)
    expect(defaultImpactTime(from, null, at)).toBe(at)
    expect(defaultImpactTime(from, null, null)).toBe(from)
    expect(defaultImpactTime(from, null, '2026-03-22T00:10:00.123456')).toBe('2026-03-22T00:10:00.123456Z')
    expect(defaultImpactTime(from, '2026-03-22T09:10:00+09:00', null)).toBe('2026-03-22T09:10:00+09:00')
  })
})

describe('TimelineImpactSection', () => {
  it.each([
    ['not_recorded', `この時点の関係は記録されていません（記録は ${formatIsoInTimeZone(from, timeZone)} から）。`],
    ['unknown_target', 'この対象の関係の記録がありません。'],
    ['unsupported_type', 'この種類の対象の影響範囲は出せません。'],
    ['absent_at_time', `この時点の観測では、この対象は見えていませんでした（直前: ${formatIsoInTimeZone(from, timeZone)}、直後: ${formatIsoInTimeZone(to, timeZone)}）。`],
    ['stale', `この時点の前後は ${formatIsoInTimeZone(from, timeZone)} と ${formatIsoInTimeZone(to, timeZone)} に観測しています。その間の変化は反映していません。`],
  ])('%s の説明を出す', async (status, message) => {
    show({ status })
    expect(await screen.findByText(message)).toBeInTheDocument()
  })

  it.each([
    ['HostSystem', true], ['Datastore', true], ['VirtualMachine', false], [null, false],
  ])('起点が %s ならマウントの変化の欄を関係の変化の後に出す（%s）', async (entityType, shown) => {
    show({ target: { ...vm, entity_type: entityType }, changes: { items: [], total: 0 } })
    await screen.findByText(/の関係（/)
    const summary = screen.queryByText('マウントの変化')
    expect(Boolean(summary)).toBe(shown)
    if (summary) {
      const changes = screen.getByText(/期間中の変化/).closest('details')!
      expect(changes.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      // 開くまで読まない（影響範囲の 1 回だけ）。
      expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1)
    }
  })

  it.each([
    ['HostSystem', true], ['Datastore', false], ['VirtualMachine', false], [null, false],
  ])('起点が %s ならパスと LUN の変化の欄をマウントの変化の後に出す（%s。Issue #562 の PR F2）', async (entityType, shown) => {
    show({ target: { ...vm, entity_type: entityType }, changes: { items: [], total: 0 } })
    await screen.findByText(/の関係（/)
    const summary = screen.queryByText('パスと LUN の変化')
    expect(Boolean(summary)).toBe(shown)
    if (summary) {
      const mounts = screen.getByText('マウントの変化')
      expect(mounts.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
    // 開くまで読まない（影響範囲の 1 回だけ）。
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1)
  })

  it('パスと LUN の変化の欄を開くと、起点のホストと期間で読み、影響範囲を読み直す間も欄を保つ', async () => {
    const paths = {
      status: 'ok', first_success_at: from, last_started_at: to, last_success_at: to, last_failure_at: null,
      last_error: null, last_warning: null, last_warning_at: null, target: host, recorded_since: from,
      full_interval_seconds: 3600, full_read_at: to, full_status: 'ok', paths_verified_at: to,
      luns: [], luns_total: 0, paths_total: 0, hidden_path_names: 0, hidden_luns: 0,
      changes: [{
        id: 1, key: 'path', kind: 'change', path_name: 'vmhba1:C0:T0:L1', adapter: 'vmhba1', device_id: 'naa.1',
        host_scoped: false, old_value: { state: 'active' }, new_value: { state: 'dead' }, truncated: false,
        changed_after: from, observed_at: at,
      }],
      changes_total: 1, hidden_change_names: 0, hidden_change_devices: 0, summary_over: 20,
    }
    const pending: Array<(response: Response) => void> = []
    const pathUrls: string[] = []
    let impacts = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes('/storage/paths')) {
        pathUrls.push(String(input))
        return Promise.resolve(jsonResponse(paths))
      }
      impacts += 1
      if (impacts === 1) return Promise.resolve(jsonResponse({ ...impact, target: host }))
      return new Promise<Response>((resolve) => pending.push(resolve))
    }))
    render(<TimelineImpactSection
      vcenterId={vcenterId} entityMoid="host-2" period={{ from, to, defaultAt: at, anchor: null }}
      timeZone={timeZone} onFilterEntity={vi.fn()}
    />)
    const details = (await screen.findByText('パスと LUN の変化')).closest('details')!
    details.open = true
    fireEvent(details, new Event('toggle'))
    await within(details).findByText(/vmhba1:C0:T0:L1/)
    expect(pathUrls).toHaveLength(1)
    expect(Object.fromEntries(new URL(pathUrls[0], 'http://localhost').searchParams))
      .toEqual({ vcenter_id: vcenterId, host_moid: 'host-2', from, to })
    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'end' } })
    expect(await screen.findByText('影響範囲を読み込み中…')).toBeInTheDocument()
    expect(details.isConnected).toBe(true)
    expect(details.open).toBe(true)
    await act(async () => pending[0](jsonResponse({ ...impact, target: host })))
    await screen.findByText(/esx-02 の関係/)
    expect(details.isConnected).toBe(true)
    expect(details.open).toBe(true)
    expect(pathUrls).toHaveLength(1)
  })

  it('未収集のとき設定の vCenter 一覧に案内する', async () => {
    show({ status: 'not_recorded', recorded_since: null })
    expect(await screen.findByText(/まだ関係を収集していません/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '設定の vCenter 一覧' })).toHaveAttribute('href', '#/settings/vcenters')
  })

  it('記録や前後の観測がないときも案内する', async () => {
    show({ status: 'stale', observed_before: null, observed_after: null, last_success_at: null })
    expect(await screen.findByText(/その間の変化は反映していません/)).toHaveTextContent('直前の観測なし・直後の観測なし')
    expect(screen.getByText(/最後の収集/)).toHaveTextContent('未収集')
  })

  it('種類別の件数、折りたたみ、表示上限、現在見えない項目を出し、moid で絞る', async () => {
    const onFilterEntity = show({
      groups: [
        { relation: 'hosts', items: [{ ...host, removed: true }], total: 1 },
        {
          relation: 'vms',
          items: Array.from({ length: 8 }, (_, i) => ({ ...vm, moid: `vm-${i}`, name: `app-${i}`, removed: false })),
          total: 10,
        },
      ],
    })
    expect(await screen.findByText('ホスト（1 件）')).toBeInTheDocument()
    expect(screen.getByText('（現在は見えない）')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'esx-02 で絞る' }))
    expect(onFilterEntity).toHaveBeenCalledWith('esx-02', vcenterId, 'host-2')
    const summary = screen.getByRole('heading', { level: 4, name: 'VM（10 件）' })
    expect(summary.closest('details')).not.toHaveAttribute('open')
    expect(within(summary.closest('details')!).getByText('ほか 2 件')).toBeInTheDocument()
    expect(screen.getByText(/最後の収集/)).toHaveTextContent(formatIsoInTimeZone(to, timeZone))
  })

  it('5 件までは開いたまま、6 件からは折りたたみ、0 件の区分は見出しだけを出す（区分の部品の切り出しの前後で同じ）', async () => {
    const items = (n: number, prefix: string) =>
      Array.from({ length: n }, (_, i) => ({ ...vm, moid: `${prefix}-${i}`, name: `${prefix}-${i}`, removed: false }))
    show({
      groups: [
        { relation: 'cluster', items: [], total: 0 },
        { relation: 'datastores', items: items(5, 'ds'), total: 5 },
        { relation: 'networks', items: items(6, 'net'), total: 6 },
      ],
    })
    const empty = await screen.findByRole('heading', { level: 4, name: 'クラスタ（0 件）' })
    expect(empty.closest('details')).toBeNull()
    expect(empty.parentElement!.querySelector('ul')).toBeNull()
    const five = screen.getByRole('heading', { level: 4, name: 'データストア（5 件）' })
    expect(five.closest('details')).toBeNull()
    expect(within(five.parentElement!).getAllByRole('button')).toHaveLength(5)
    expect(within(five.parentElement!).queryByText(/^ほか/)).not.toBeInTheDocument()
    const six = screen.getByRole('heading', { level: 4, name: 'ネットワーク（6 件）' })
    expect(six.closest('details')).not.toBeNull()
    expect(within(six.closest('details')!).getByRole('button', { name: 'net-0 で絞る' })).toHaveTextContent('net-0')
    // 区分の順は応答のまま
    expect(screen.getAllByRole('heading', { level: 4 }).map((h) => h.textContent))
      .toEqual(['クラスタ（0 件）', 'データストア（5 件）', 'ネットワーク（6 件）'])
  })

  it('同時刻・同じ種類の開始と終了を一行にまとめ、残りを個別に表示する', async () => {
    show({
      changes: { items: [
        { kind: 'vm_host', other: { ...host, moid: 'host-3', name: 'esx-03' }, at, action: 'opened' },
        { kind: 'vm_host', other: host, at, action: 'closed' },
        { kind: 'vm_host', other: { ...host, moid: 'host-4', name: 'esx-04' }, at: to, action: 'opened' },
        { kind: 'host_cluster', other: { moid: 'domain-c1', entity_type: 'ClusterComputeResource', name: 'cluster-a' }, at, action: 'closed' },
      ], total: 5 },
    })
    const summary = await screen.findByText('期間中の変化（関係の開始・終了 5 件）')
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText(/ホスト: esx-02 → esx-03/)).toHaveTextContent(formatIsoInTimeZone(at, timeZone))
    expect(within(details).queryByText(/esx-02.*終了|esx-03.*開始/)).not.toBeInTheDocument()
    expect(within(details).getByText(/esx-04.*開始/)).toHaveTextContent(formatIsoInTimeZone(to, timeZone))
    expect(within(details).getByText(/cluster-a.*終了/)).toHaveTextContent(formatIsoInTimeZone(at, timeZone))
    expect(within(details).getByText('ほか 1 件')).toBeInTheDocument()
  })

  const lun = (element: string, host: string | null = null, hostName: string | null = null) => ({
    element: host ? `${host}/${element}` : element, device_id: element, host_moid: host, host_name: hostName,
  })
  const luns = (overrides: Record<string, unknown> = {}) => ({
    status: 'ok', recorded_since: from, last_success_at: at,
    items: [lun('naa.600a'), lun('t10.ata_disk', 'host-2', 'esx-02'), lun('mpx.vmhba0:c0:t0:l0', 'host-9', null)],
    total: 3,
    ...overrides,
  })

  it('LUN のグループを出し、絞り込みのボタンにしない。ホストで区別するデバイスはホストを添える', async () => {
    show({
      groups: [{ relation: 'datastores', items: [{ moid: 'ds-1', entity_type: 'Datastore', name: 'ds-a', removed: false }], total: 1 }],
      luns: luns(),
    })
    const heading = await screen.findByRole('heading', { level: 4, name: 'LUN（3 件）' })
    const group = heading.closest('.timeline-impact__group') as HTMLElement
    expect(within(group).queryByRole('button')).not.toBeInTheDocument()
    expect(within(group).queryByRole('link')).not.toBeInTheDocument()
    const items = within(group).getAllByRole('listitem').map((item) => item.textContent)
    expect(items).toEqual(['naa.600a', 't10.ata_disk（ホスト: esx-02）', 'mpx.vmhba0:c0:t0:l0（ホスト: host-9）'])
    // 保存した要素（ホストの moid/デバイス ID）はそのまま出さない。
    expect(within(group).queryByText(/host-2\//)).not.toBeInTheDocument()
    // 既存のグループの絞り込みは今までどおり。
    expect(screen.getByRole('button', { name: 'ds-a で絞る' })).toBeInTheDocument()
  })

  it('LUN が多いときは折りたたみ、表示上限を超えたぶんを件数で出す', async () => {
    show({ luns: luns({ items: Array.from({ length: 6 }, (_, i) => lun(`naa.60${i}`)), total: 250 }) })
    const heading = await screen.findByRole('heading', { level: 4, name: 'LUN（250 件）' })
    const details = heading.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText('ほか 244 件')).toBeInTheDocument()
  })

  it.each([
    [{ status: 'not_recorded', items: [], total: 0 }, `この時点の LUN の対応は記録されていません（記録は ${formatIsoInTimeZone(from, timeZone)} から）。`],
    [{ status: 'not_recorded', recorded_since: null, last_success_at: null, items: [], total: 0 }, 'LUN の対応はまだ記録していません。'],
    [{ status: 'stale' }, `LUN の対応の最後の記録は ${formatIsoInTimeZone(at, timeZone)} です。その後の変化は反映していません。`],
    [{ status: 'stale', last_success_at: null }, 'LUN の対応の記録が成功していません。変化は反映していません。'],
  ])('LUN の対応が無い・古いときに説明を出す（%o）', async (overrides, message) => {
    show({ luns: luns(overrides) })
    const heading = await screen.findByRole('heading', { level: 4, name: /^LUN/ })
    expect(within(heading.closest('.timeline-impact__group') as HTMLElement).getByText(message)).toBeInTheDocument()
    // 記録が無いときは件数を出さない（「LUN（0 件）」と読み違えないため）。
    expect(heading).toHaveTextContent(overrides.status === 'not_recorded' ? 'LUN（記録なし）' : 'LUN（3 件）')
  })

  it.each([
    ['VirtualMachine', 'ok', false],
    ['HostSystem', 'ok', false],
    ['Datastore', 'ok', true],
    ['HostSystem', 'stale', true],
  ])('%s が起点で %s の 0 件のとき、LUN のグループを出すか（%s）', async (entityType, status, shown) => {
    show({ target: { ...vm, entity_type: entityType }, luns: luns({ status, items: [], total: 0 }) })
    expect(await screen.findByText(/の関係（/)).toBeInTheDocument()
    if (shown) {
      expect(screen.getByRole('heading', { level: 4, name: 'LUN（0 件）' })).toBeInTheDocument()
    } else {
      // NFS だけを使うホスト・VM で、毎回「LUN（0 件）」を出さない（「パスと LUN の変化」の欄の見出しは別）。
      expect(screen.queryByText(/LUN/, { ignore: 'script, style, .timeline-path-changes > summary' })).not.toBeInTheDocument()
      expect(document.querySelector('.timeline-impact__groups')).not.toBeInTheDocument()
    }
  })

  it('LUN の欄が無い応答（データストア・ホスト・VM 以外、古いサーバー）は今までどおり出す', async () => {
    show({ groups: [{ relation: 'hosts', items: [{ ...host, removed: false }], total: 1 }] })
    expect(await screen.findByText('ホスト（1 件）')).toBeInTheDocument()
    expect(screen.queryByText(/LUN/)).not.toBeInTheDocument()
    expect(document.querySelectorAll('.timeline-impact__group')).toHaveLength(1)
  })

  it('データストアと LUN の変化を、関係の変化と同じ一覧に出し、要約の文言で LUN も含むと分かるようにする', async () => {
    show({
      target: { moid: 'datastore-1', entity_type: 'Datastore', name: 'ds-a' },
      luns: luns(),
      changes: { items: [
        { kind: 'datastore_lun', other: { moid: 'naa.600a', entity_type: 'StorageDevice', name: 'naa.600a' }, at, action: 'closed' },
        { kind: 'datastore_lun', other: { moid: 'naa.600b', entity_type: 'StorageDevice', name: 'naa.600b' }, at, action: 'opened' },
        { kind: 'datastore_lun', other: { moid: 'host-2/t10.a', entity_type: 'StorageDevice', name: 't10.a（esx-02）' }, at: to, action: 'opened' },
      ], total: 3 },
    })
    const details = (await screen.findByText('期間中の変化（関係と LUN の開始・終了 3 件）')).closest('details')!
    expect(within(details).getByText(/データストアと LUN: naa.600a → naa.600b/)).toBeInTheDocument()
    expect(within(details).getByText(/t10.a（esx-02）（データストアと LUNの関係が開始）/)).toBeInTheDocument()
  })

  it('LUN を groups に入れると古い画面の型が応答全体を読めないため、別の欄で受け取る', () => {
    const item = { moid: 'naa.600a', entity_type: 'StorageDevice', name: 'naa.600a', removed: false }
    expect(inventoryImpactResponseSchema.safeParse({ ...impact, groups: [{ relation: 'luns', items: [item], total: 1 }] }).success).toBe(false)
    expect(inventoryImpactResponseSchema.safeParse({ ...impact, luns: luns() }).success).toBe(true)
    expect(inventoryImpactResponseSchema.safeParse(impact).success).toBe(true)
  })

  it('置き換わった要求を中止し、応答が遅れて届いても新しい結果を保持する', async () => {
    const requests: { signal?: AbortSignal | null; resolve: (response: Response) => void }[] = []
    vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) =>
      new Promise<Response>((resolve) => requests.push({ signal: init?.signal, resolve })),
    ))
    render(
      <StrictMode>
        <TimelineImpactSection
          vcenterId={vcenterId} entityMoid="vm-12" period={{ from, to, defaultAt: at, anchor: null }}
          timeZone={timeZone} onFilterEntity={vi.fn()}
        />
      </StrictMode>,
    )
    const live = screen.getByRole('region', { name: '影響範囲' }).querySelector('[aria-live="polite"]')
    await waitFor(() => expect(requests).toHaveLength(1))
    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'end' } })
    await waitFor(() => expect(requests).toHaveLength(2))
    expect(requests[0].signal?.aborted).toBe(true)
    expect(requests[1].signal?.aborted).toBe(false)
    await act(async () => {
      requests[1].resolve(jsonResponse({ ...impact, target: { ...vm, name: '新しい結果' } }))
    })
    expect(await screen.findByText(/新しい結果 の関係/)).toBeInTheDocument()
    await act(async () => {
      requests[0].resolve(jsonResponse({ ...impact, target: { ...vm, name: '古い結果' } }))
    })
    expect(screen.queryByText(/古い結果/)).not.toBeInTheDocument()
    expect(screen.getByText(/新しい結果 の関係/)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '影響範囲' }).querySelector('[aria-live="polite"]')).toBe(live)
  })
  it('時点を選び直して影響範囲を読み直す間も、開いたマウントの変化の欄と結果を保つ（PR #636 の指摘）', async () => {
    const mounts = {
      status: 'ok', first_success_at: from, last_started_at: to, last_success_at: to, last_failure_at: null,
      last_error: null, last_warning: null, last_warning_at: null, recorded_since: from, target: host,
      mounts: [], mounts_total: 0, changes_total: 1,
      changes: [{
        id: 1, host_moid: 'host-2', host_name: 'esx-02', datastore_moid: 'datastore-1', datastore_name: 'nfs-a',
        kind: 'removed', old_value: { mounted: true, accessible: true, inaccessible_reason: null, datastore_type: 'NFS' },
        new_value: null, truncated: false, changed_after: from, observed_at: at,
      }],
    }
    const pending: Array<(response: Response) => void> = []
    let impacts = 0
    let mountRequests = 0
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes('/storage/mounts')) {
        mountRequests += 1
        return Promise.resolve(jsonResponse(mounts))
      }
      impacts += 1
      if (impacts === 1) return Promise.resolve(jsonResponse({ ...impact, target: host }))
      return new Promise<Response>((resolve) => pending.push(resolve))
    }))
    render(<TimelineImpactSection
      vcenterId={vcenterId} entityMoid="host-2" period={{ from, to, defaultAt: at, anchor: null }}
      timeZone={timeZone} onFilterEntity={vi.fn()}
    />)
    const details = (await screen.findByText('マウントの変化')).closest('details')!
    details.open = true
    fireEvent(details, new Event('toggle'))
    await within(details).findByText(/nfs-a/)
    expect(mountRequests).toBe(1)

    fireEvent.change(screen.getByLabelText('影響範囲の時点'), { target: { value: 'end' } })
    expect(await screen.findByText('影響範囲を読み込み中…')).toBeInTheDocument()
    // 読み直しの間も、同じ欄が開いたまま結果を出している。
    expect(details.isConnected).toBe(true)
    expect(details.open).toBe(true)
    expect(within(details).getByText(/nfs-a/)).toBeInTheDocument()
    await act(async () => pending[0](jsonResponse({ ...impact, target: host })))
    await screen.findByText(/esx-02 の関係/)
    expect(details.isConnected).toBe(true)
    expect(details.open).toBe(true)
    expect(mountRequests).toBe(1)
  })
})
