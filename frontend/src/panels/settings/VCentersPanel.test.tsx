/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { GENERIC_API_ERROR } from '../../api'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { DISPLAY_TIME_ZONE_STORAGE_KEY } from '../../datetime/timeZoneStorage'

import { VCentersPanel } from './VCentersPanel'

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('VCentersPanel protocol selector', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  beforeEach(() => {
    vi.stubGlobal('confirm', vi.fn(() => true))
  })

  it.each([true, false])('vCenter ごとに収集の履歴と件数を表示する（収集有効: %s）', async (enabled) => {
    const id = '11111111-1111-4111-8111-111111111111'
    const at = '2026-04-24T00:00:00Z'
    const failure = '2026-04-24T00:05:00Z'
    const warning = '2026-04-24T00:10:00Z'
    const zone = 'Asia/Tokyo'
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, zone)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          enabled, config_enabled: enabled, interval_seconds: 300, timeout_seconds: 60,
          vcenters: [{
            vcenter_id: id, vcenter_name: 'lab', is_enabled: true, first_success_at: at,
            last_started_at: failure, last_success_at: at, last_failure_at: failure,
            last_error: 'NoPermission: 権限不足', last_warning: '関係の件数が急減', last_warning_at: warning,
            object_count: 0, relation_count: 21,
          }],
        })
      : jsonResponse([{
          id, name: 'lab', host: 'vc.example.local', protocol: 'https', port: 443, username: 'operator',
          is_enabled: true, verify_ssl: true, created_at: at,
        }])))

    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    expect(await screen.findByText(/接続先での権限を確認してください。権限不足（種類: NoPermission）/)).toBeInTheDocument()
    expect(screen.getByText('関係の件数が急減')).toBeInTheDocument()
    for (const time of [at, failure, warning]) {
      expect(screen.getByText(formatIsoInTimeZone(time, zone))).toBeInTheDocument()
    }
    expect(screen.getByText('最後の成功')).toBeInTheDocument()
    expect(screen.getByText('最後の失敗')).toBeInTheDocument()
    expect(screen.getByText(/管理対象 0 件、関係 21 件/)).toBeInTheDocument()
    expect(Boolean(screen.queryByText('関係の収集は無効です。'))).toBe(!enabled)
  })

  const center = {
    id: '11111111-1111-4111-8111-111111111111', name: 'lab', host: 'vc.example.local',
    protocol: 'https', port: 443, username: 'operator', is_enabled: false, verify_ssl: true,
    created_at: '2026-04-24T00:00:00Z',
  }
  const inventory = { enabled: true, config_enabled: true, interval_seconds: 300, timeout_seconds: 60, vcenters: [] }

  it.each([
    [true, '2026-04-24T00:00:00Z', '失敗中'],
    [true, '2026-04-24T00:10:00Z', '過去の失敗'],
    [false, '2026-04-24T00:00:00Z', '無効（スケジューラ、関係の収集、または構成の読み取りが無効のため収集しません）'],
  ])('構成の読み取りの状態を表示する（有効: %s、最後の成功: %s）', async (enabled, success, label) => {
    const failure = '2026-04-24T00:05:00Z'
    const warning = '2026-04-24T00:06:00Z'
    const error = 'ConfigReadTimeout: 構成の読み取りがタイムアウトしました。'
    const zone = 'UTC'
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, zone)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          ...inventory, config_enabled: enabled,
          vcenters: [{
            vcenter_id: center.id, vcenter_name: center.name, is_enabled: true,
            first_success_at: null, last_started_at: null, last_success_at: null, last_failure_at: null,
            last_error: null, last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
            config_last_success_at: success, config_last_failure_at: failure, config_last_error: error,
            config_last_warning: '構成の差分が多数あります。', config_last_warning_at: warning, config_deferred_count: 0,
          }],
        })
      : jsonResponse([{ ...center, is_enabled: true }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const section = within(await screen.findByRole('group', { name: '構成の読み取り' }))
    expect(section.getByText(label)).toBeInTheDocument()
    expect(section.queryByText(label === '失敗中' ? '過去の失敗' : '失敗中')).not.toBeInTheDocument()
    expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, zone))
    expect(section.getByText('最後の失敗')).toHaveTextContent(formatIsoInTimeZone(failure, zone))
    expect(section.getByText('警告')).toHaveTextContent(formatIsoInTimeZone(warning, zone))
    expect(section.getByText('構成の差分が多数あります。')).toBeInTheDocument()
    expect(section.getByText('読み残した VM 0 台')).toBeInTheDocument()
    if (label === '過去の失敗') expect(section.getByText(/この後、/)).toHaveTextContent(formatIsoInTimeZone(success, zone))
    expect(section.getByText(/INVENTORY_SYNC_TIMEOUT_SECONDS/)).toBeInTheDocument()
    const summary = section.getByText('詳細')
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText(error)).toBeInTheDocument()
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
  })

  it.each([
    [true, '2026-04-24T00:00:00Z', '失敗中'],
    [true, '2026-04-24T00:10:00Z', '過去の失敗'],
    [false, '2026-04-24T00:00:00Z', '無効（スケジューラ、関係の収集、または状態の読み取りが無効のため収集しません）'],
  ])('状態の読み取りの状態を表示する（有効: %s、最後の成功: %s）', async (enabled, success, label) => {
    const failure = '2026-04-24T00:05:00Z'
    const warning = '2026-04-24T00:06:00Z'
    const error = 'EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。'
    const zone = 'UTC'
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, zone)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          ...inventory, state_enabled: enabled,
          vcenters: [{
            vcenter_id: center.id, vcenter_name: center.name, is_enabled: true,
            first_success_at: null, last_started_at: null, last_success_at: null, last_failure_at: null,
            last_error: null, last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
            state_last_success_at: success, state_last_failure_at: failure, state_last_error: error,
            state_last_warning: '状態の読み取りに 70 秒かかりました（取り分は 60 秒）。', state_last_warning_at: warning,
            state_object_count: 23,
          }],
        })
      : jsonResponse([{ ...center, is_enabled: true }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const section = within(await screen.findByRole('group', { name: '状態の読み取り' }))
    expect(section.getByText(label)).toBeInTheDocument()
    expect(section.queryByText(label === '失敗中' ? '過去の失敗' : '失敗中')).not.toBeInTheDocument()
    expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, zone))
    expect(section.getByText('最後の失敗')).toHaveTextContent(formatIsoInTimeZone(failure, zone))
    expect(section.getByText('警告')).toHaveTextContent(formatIsoInTimeZone(warning, zone))
    expect(section.getByText('状態の読み取りに 70 秒かかりました（取り分は 60 秒）。')).toBeInTheDocument()
    expect(section.getByText('VM とホスト 23 件')).toBeInTheDocument()
    expect(section.getByText(/INVENTORY_SYNC_TIMEOUT_SECONDS/)).toBeInTheDocument()
    const details = section.getByText('詳細').closest('details')!
    expect(within(details).getByText(error)).toBeInTheDocument()
    // 構成の読み取りの欄には、状態の失敗を出さない。
    expect(within(screen.getByRole('group', { name: '構成の読み取り' })).queryByText('失敗中')).not.toBeInTheDocument()
  })

  it('状態の読み取りが成功だけなら最後の成功と件数を出し、記録が無ければ未収集と出す', async () => {
    const success = '2026-04-24T00:10:00Z'
    const other = { ...center, id: '22222222-2222-4222-8222-222222222222', name: 'empty' }
    const base = {
      is_enabled: true, first_success_at: null, last_started_at: null, last_success_at: null, last_failure_at: null,
      last_error: null, last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
    }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          ...inventory, state_enabled: true,
          vcenters: [
            { ...base, vcenter_id: center.id, vcenter_name: center.name,
              state_last_success_at: success, state_last_failure_at: null, state_object_count: 5 },
            { ...base, vcenter_id: other.id, vcenter_name: other.name },
          ],
        })
      : jsonResponse([{ ...center, is_enabled: true }, { ...other, is_enabled: true }])))
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    await screen.findAllByRole('group', { name: '状態の読み取り' })
    const [recorded, empty] = screen.getAllByRole('group', { name: '状態の読み取り' }).map((group) => within(group))
    expect(recorded.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, 'UTC'))
    expect(recorded.getByText('VM とホスト 5 件')).toBeInTheDocument()
    expect(recorded.queryByText(/失敗/)).not.toBeInTheDocument()
    expect(recorded.queryByText(/警告/)).not.toBeInTheDocument()
    expect(empty.getByText('最後の成功 未収集')).toBeInTheDocument()
    expect(empty.queryByText(/VM とホスト/)).not.toBeInTheDocument()
  })

  describe('ストレージの記録（Issue #562）', () => {
    const success = '2026-04-24T00:00:00Z'
    const failure = '2026-04-24T00:05:00Z'
    const warning = '2026-04-24T00:06:00Z'
    const zone = 'UTC'
    const time = (at: string) => formatIsoInTimeZone(at, zone)
    const ok = {
      mount_last_success_at: success, mount_last_failure_at: null, mount_last_error: null,
      mount_last_warning: null, mount_last_warning_at: null, mount_object_count: 12,
      mapping_last_success_at: success, mapping_last_failure_at: null, mapping_last_error: null,
      mapping_last_warning: null, mapping_last_warning_at: null, mapping_object_count: 3,
    }

    async function showStorage(
      fields: Record<string, unknown>,
      { mount = true, mapping = true, connection = true }: { mount?: boolean; mapping?: boolean; connection?: boolean } = {},
    ) {
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, zone)
      const status = {
        ...inventory, state_enabled: true, mount_enabled: mount, mapping_enabled: mapping,
        mount_interval_seconds: 300, mapping_interval_seconds: 3600,
        vcenters: [{
          vcenter_id: center.id, vcenter_name: center.name, is_enabled: connection,
          first_success_at: null, last_started_at: null, last_success_at: null, last_failure_at: null,
          last_error: null, last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
          ...ok, ...fields,
        }],
      }
      vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
        ? jsonResponse(status)
        : jsonResponse([{ ...center, is_enabled: connection }])))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      return screen.findByRole('group', { name: 'ストレージの記録' })
    }

    it('普段はマウントと LUN の対応を 1 行ずつ出し、折りたたみを出さない', async () => {
      const section = await showStorage({})
      const lines = within(section).getAllByRole('listitem')
      expect(lines.map((line) => line.textContent)).toEqual([
        `マウント: 最後の成功 ${time(success)}・12 件`,
        `LUN の対応: 最後の成功 ${time(success)}・3 件`,
      ])
      expect(section.querySelector('details')).toBeNull()
      // 古い 2 つの欄は出さない。
      expect(screen.queryByRole('group', { name: 'マウントの記録' })).not.toBeInTheDocument()
      expect(screen.queryByRole('group', { name: 'データストアと LUN の対応の記録' })).not.toBeInTheDocument()
    })

    it('未収集の行は件数を付けずに出す', async () => {
      const section = await showStorage({ mapping_last_success_at: null, mapping_object_count: null })
      expect(within(section).getAllByRole('listitem')[1]).toHaveTextContent(/^LUN の対応: 未収集$/)
    })

    it('失敗している行だけ、失敗中を出して詳細を折りたたむ', async () => {
      const section = await showStorage({
        mount_last_failure_at: failure,
        mount_last_error: 'InventoryReadTimeout: 読み取りがタイムアウトしました。',
      })
      const [mountLine, mappingLine] = within(section).getAllByRole('listitem')
      const fold = mountLine.querySelector('details')!
      expect(fold).not.toHaveAttribute('open')
      expect(fold.querySelector('summary')).toHaveTextContent(`マウント: 失敗中 最後の成功 ${time(success)}・12 件`)
      expect(within(fold).getByText('最後の失敗')).toHaveTextContent(time(failure))
      expect(within(fold).getByText(/^読み取りがタイムアウトしました。vCenter の応答/)).toBeInTheDocument()
      expect(within(fold).getByLabelText(`詳細（${center.name} のマウントの記録 のエラー）`)).toBeInTheDocument()
      expect(mappingLine.querySelector('details')).toBeNull()
      // ほかの読み取りの欄には、この失敗を出さない。
      expect(within(screen.getByRole('group', { name: '状態の読み取り' })).queryByText('失敗中')).not.toBeInTheDocument()
    })

    it('警告がある行だけ、警告ありを出して詳細を折りたたむ', async () => {
      const section = await showStorage({ mapping_last_warning: '件数が急減しました。', mapping_last_warning_at: warning })
      const [mountLine, mappingLine] = within(section).getAllByRole('listitem')
      expect(mountLine.querySelector('details')).toBeNull()
      const fold = mappingLine.querySelector('details')!
      expect(fold.querySelector('summary')).toHaveTextContent(`LUN の対応: 警告あり 最後の成功 ${time(success)}・3 件`)
      expect(within(fold).getByText('警告')).toHaveTextContent(time(warning))
      expect(within(fold).getByText('件数が急減しました。')).toBeInTheDocument()
    })

    it.each([
      [{ mount: false, mapping: false }, '無効（スケジューラ、関係の収集、またはストレージの記録の設定が無効のため収集しません）'],
      [{ connection: false }, '無効（接続が無効のため収集しません）'],
    ])('両方とも無効なら 1 行だけ出す（%o）', async (flags, text) => {
      const section = await showStorage({}, flags)
      expect(within(section).queryAllByRole('listitem')).toHaveLength(0)
      expect(within(section).getByText(text)).toBeInTheDocument()
      expect(within(section).queryByText(/最後の成功/)).not.toBeInTheDocument()
    })

    it('片方だけ無効なら、その行を無効にする', async () => {
      const section = await showStorage({}, { mapping: false })
      expect(within(section).getAllByRole('listitem').map((line) => line.textContent)).toEqual([
        `マウント: 最後の成功 ${time(success)}・12 件`,
        'LUN の対応: 無効',
      ])
    })

    it('mount_enabled・mapping_enabled の無い古い応答では出さない', async () => {
      vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
        ? jsonResponse({ ...inventory, state_enabled: true, vcenters: [] })
        : jsonResponse([{ ...center, is_enabled: true }])))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      expect(await screen.findByRole('group', { name: '状態の読み取り' })).toBeInTheDocument()
      expect(screen.queryByRole('group', { name: 'ストレージの記録' })).not.toBeInTheDocument()
    })
  })

  describe('物理 NIC の読み取り（Issue #567）', () => {
    const success = '2026-04-24T00:00:00Z'
    const failure = '2026-04-24T00:05:00Z'
    const base = {
      vcenter_id: center.id, vcenter_name: center.name, is_enabled: true, first_success_at: null, last_started_at: null,
      last_success_at: null, last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
      object_count: null, relation_count: null,
    }
    async function renderPnic(status: Record<string, unknown>, vcenter: Record<string, unknown> = {}) {
      const row = { ...base, ...vcenter }
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
        ? jsonResponse({ ...inventory, state_enabled: true, ...status, vcenters: [row] })
        : jsonResponse([{ ...center, is_enabled: row.is_enabled }])))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      await screen.findByRole('group', { name: '状態の読み取り' })
      return screen.queryByRole('group', { name: '物理 NIC の読み取り' })
    }

    it.each([
      ['設定が無効（既定）', { pnic_enabled: false }, {}, '無効（INVENTORY_STATE_PNIC_ENABLED）'],
      ['状態の読み取りが無効', { pnic_enabled: false, state_enabled: false }, {}, '無効（スケジューラ、関係の収集、または状態の読み取りが無効のため収集しません）'],
      ['接続が無効', { pnic_enabled: true }, { is_enabled: false }, '無効（接続が無効のため収集しません）'],
    ])('無効の理由を出す（%s）', async (_name, status, vcenter, text) => {
      const section = within((await renderPnic(status, vcenter))!)
      expect(section.getByText(text)).toBeInTheDocument()
      // 一度も読んでいなければ、無効の 1 行だけにする（一覧の行を高くしない）
      expect(section.queryByText(/最後の成功/)).not.toBeInTheDocument()
      // ほかの読み取りは、無効でも「未収集」を省かない
      for (const name of ['構成の読み取り', '状態の読み取り']) {
        expect(within(screen.getByRole('group', { name })).getByText('最後の成功 未収集')).toBeInTheDocument()
      }
    })

    it('止める前に読めた時刻は、無効でも出す', async () => {
      const section = within((await renderPnic({ pnic_enabled: false }, { state_pnic_last_success_at: success }))!)
      expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, 'UTC'))
    })

    it('一度も読めずに失敗が続いているときは、失敗中と未収集を出す', async () => {
      const error = 'PnicReadMissing: 物理 NIC の値を 1 台も読めませんでした。'
      const section = within((await renderPnic({ pnic_enabled: true }, { state_pnic_last_failure_at: failure, state_pnic_last_error: error }))!)
      expect(section.getByText('失敗中')).toBeInTheDocument()
      expect(section.getByText('最後の成功 未収集')).toBeInTheDocument()
      expect(section.getByText(error)).toBeInTheDocument()
      // 状態の読み取りの欄には、物理 NIC の失敗を出さない
      expect(within(screen.getByRole('group', { name: '状態の読み取り' })).queryByText('失敗中')).not.toBeInTheDocument()
    })

    it('成功・件数・警告を出す', async () => {
      const warning = '物理 NIC を読めなかったホストが 1 台あり、前回の値を引き継ぎました（値なし）。'
      const section = within((await renderPnic({ pnic_enabled: true }, {
        state_pnic_last_success_at: success, state_pnic_object_count: 8, state_pnic_last_warning: warning, state_pnic_last_warning_at: success,
      }))!)
      expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, 'UTC'))
      expect(section.getByText('物理 NIC 8 件')).toBeInTheDocument()
      expect(section.getByText(warning)).toBeInTheDocument()
      expect(section.queryByText(/無効|失敗/)).not.toBeInTheDocument()
    })

    it('pnic_enabled の無い古い応答では出さない', async () => {
      expect(await renderPnic({})).toBeNull()
    })
  })

  describe('分散スイッチの読み取り（Issue #567）', () => {
    const success = '2026-04-24T00:00:00Z'
    const failure = '2026-04-24T00:05:00Z'
    const NO_TARGETS = '分散ポートグループが見えないため、読み取っていません'
    async function renderDvs(status: Record<string, unknown>, vcenter: Record<string, unknown> = {}) {
      const row = {
        vcenter_id: center.id, vcenter_name: center.name, is_enabled: true, first_success_at: null, last_started_at: null,
        last_success_at: null, last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
        object_count: null, relation_count: null, config_dvs_has_targets: true, ...vcenter,
      }
      localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, 'UTC')
      vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
        ? jsonResponse({ ...inventory, config_enabled: true, ...status, vcenters: [row] })
        : jsonResponse([{ ...center, is_enabled: row.is_enabled }])))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      await screen.findByRole('group', { name: '構成の読み取り' })
      return screen.queryByRole('group', { name: '分散スイッチの読み取り' })
    }

    it.each([
      ['設定が無効（既定）', { dvs_enabled: false }, {}, '無効（INVENTORY_CONFIG_DVS_ENABLED）'],
      ['設定が無効で、読む対象も無い', { dvs_enabled: false }, { config_dvs_has_targets: false }, '無効（INVENTORY_CONFIG_DVS_ENABLED）'],
      ['構成の読み取りが無効', { dvs_enabled: false, config_enabled: false }, {}, '無効（スケジューラ、関係の収集、または構成の読み取りが無効のため収集しません）'],
      ['接続が無効', { dvs_enabled: true }, { is_enabled: false }, '無効（接続が無効のため収集しません）'],
    ])('無効の理由だけを出す（%s）', async (_name, status, vcenter, text) => {
      const group = (await renderDvs(status, vcenter))!
      expect(group.textContent).toBe(`分散スイッチの読み取り${text}`)
    })

    it('読む対象が無ければ、失敗や未収集でなく、そのことを出す', async () => {
      const group = (await renderDvs({ dvs_enabled: true }, { config_dvs_has_targets: false }))!
      expect(group.textContent).toBe(`分散スイッチの読み取り${NO_TARGETS}`)
    })

    it('読む対象が無くなっても、最後の成功は残す', async () => {
      const section = within((await renderDvs({ dvs_enabled: true }, { config_dvs_has_targets: false, config_dvs_last_success_at: success }))!)
      expect(section.getByText(NO_TARGETS)).toBeInTheDocument()
      expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, 'UTC'))
    })

    it.each([['関係をまだ読めていない', null], ['対象はある', true]])('まだ読めていなければ未収集と出す（%s）', async (_name, hasTargets) => {
      const group = (await renderDvs({ dvs_enabled: true }, { config_dvs_has_targets: hasTargets }))!
      expect(group.textContent).toBe('分散スイッチの読み取り最後の成功 未収集')
    })

    it('一度も読めずに失敗が続いているときは、失敗中と未収集と理由を出す', async () => {
      const error = 'DvsReadMissing: 分散スイッチの値を 1 つも読めませんでした。'
      const section = within((await renderDvs({ dvs_enabled: true }, { config_dvs_last_failure_at: failure, config_dvs_last_error: error }))!)
      expect(section.getByText('失敗中')).toBeInTheDocument()
      expect(section.getByText('最後の成功 未収集')).toBeInTheDocument()
      expect(section.getByText(error)).toBeInTheDocument()
      expect(within(screen.getByRole('group', { name: '構成の読み取り' })).queryByText('失敗中')).not.toBeInTheDocument()
    })

    it('成功・件数・警告を出す', async () => {
      const warning = '分散スイッチの構成を読めなかった対象が 1 件あり、前回の値を残しました。'
      const section = within((await renderDvs({ dvs_enabled: true }, {
        config_dvs_last_success_at: success, config_dvs_object_count: 12, config_dvs_last_warning: warning, config_dvs_last_warning_at: success,
      }))!)
      expect(section.getByText('最後の成功')).toHaveTextContent(formatIsoInTimeZone(success, 'UTC'))
      expect(section.getByText('分散スイッチと分散ポートグループ 12 件')).toBeInTheDocument()
      expect(section.getByText(warning)).toBeInTheDocument()
      expect(section.queryByText(/無効|失敗|見えない/)).not.toBeInTheDocument()
    })

    it('dvs_enabled の無い古い応答では出さない', async () => {
      expect(await renderDvs({})).toBeNull()
    })
  })

  it('state_enabled の無い古い応答では状態の読み取りを出さない', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({ ...inventory, vcenters: [] })
      : jsonResponse([{ ...center, is_enabled: true }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    expect(await screen.findByRole('group', { name: '構成の読み取り' })).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: '状態の読み取り' })).not.toBeInTheDocument()
  })

  it.each([
    ['InventoryReadsClosed', 'インベントリの読み取り受付は終了しました。', '収集が再開しない場合は管理者に連絡してください。'],
    ['InventoryReadTimeout', '読み取りがタイムアウトしました。', 'インベントリの収集のタイムアウト設定（INVENTORY_SYNC_TIMEOUT_SECONDS）'],
    ['InventoryReadStillRunning', '前回の読み取りがまだ実行中です。', '次の収集で自動的にやり直します。'],
    ['InventoryWorkerUnavailable', '専用スレッドに空きがありません。', '次の収集で自動的にやり直します。'],
  ])('%s の案内は関係と構成の両方に出る', async (type, detail, guidance) => {
    const error = `${type}: ${detail}`
    const failure = center.created_at
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({ ...inventory, vcenters: [{
        vcenter_id: center.id, vcenter_name: center.name, is_enabled: true, first_success_at: null,
        last_started_at: null, last_success_at: null, last_failure_at: failure, last_error: error,
        last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
        config_last_failure_at: failure, config_last_error: error, config_deferred_count: null,
      }] })
      : jsonResponse([{ ...center, is_enabled: true }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    for (const name of ['関係の収集', '構成の読み取り']) {
      const group = within(await screen.findByRole('group', { name }))
      expect(await group.findByText(new RegExp(`種類: ${type}`))).toHaveTextContent(guidance)
      expect(group.getByText('失敗中')).toBeInTheDocument()
    }
    expect(within(screen.getByRole('group', { name: '構成の読み取り' })).queryByText(/読み残した VM/)).not.toBeInTheDocument()
  })

  it.each([true, false])('構成の状態は一覧より状態 API の接続設定を優先する（有効: %s）', async (enabled) => {
    const failure = center.created_at
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({ ...inventory, vcenters: [{
        vcenter_id: center.id, vcenter_name: center.name, is_enabled: enabled, first_success_at: null,
        last_started_at: null, last_success_at: null, last_failure_at: null, last_error: null,
        last_warning: null, last_warning_at: null, object_count: null, relation_count: null,
        config_last_failure_at: failure,
      }] })
      : jsonResponse([{ ...center, is_enabled: !enabled }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const group = within(await screen.findByRole('group', { name: '構成の読み取り' }))
    if (enabled) {
      expect(group.getByText('失敗中')).toBeInTheDocument()
      expect(group.queryByText(/接続が無効/)).not.toBeInTheDocument()
    } else {
      expect(group.getByText('無効（接続が無効のため収集しません）')).toBeInTheDocument()
      expect(group.queryByText('失敗中')).not.toBeInTheDocument()
    }
  })

  it.each([
    [true, '有効', true, '無効にする'],
    [false, '無効', false, '有効にする'],
  ])('一覧の「有効」列は折り返さないバッジで示し、行の操作は動詞にする（有効: %s → %s）', async (isEnabled, label, success, action) => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse(inventory)
      : jsonResponse([{ ...center, is_enabled: isEnabled }])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const row = (await screen.findByText('lab')).closest('tr')!
    const badge = within(row).getByText(label)
    expect(badge).toHaveClass('badge')
    expect(badge.classList.contains('badge--success')).toBe(success)
    expect(badge.closest('td')).toHaveClass('vcenter-list__flag')
    expect(within(row).getByText('はい').closest('td')).toHaveClass('vcenter-list__flag')
    // 状態（バッジ）と操作（ボタン）を同じ語にしない
    expect(within(row).getByRole('button', { name: action })).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: label })).not.toBeInTheDocument()
  })

  describe('削除・無効化の確認（Issue #512）', () => {
    function stubList(isEnabled: boolean) {
      const calls: { method: string; url: string; body?: unknown }[] = []
      vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/inventory/status') return jsonResponse(inventory)
        const method = init?.method ?? 'GET'
        if (method !== 'GET') {
          calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
          return method === 'DELETE' ? new Response(null, { status: 204 }) : jsonResponse({ ...center, is_enabled: !isEnabled })
        }
        return jsonResponse([{ ...center, is_enabled: isEnabled }])
      }))
      return calls
    }

    async function openRow() {
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      return (await screen.findByText('lab')).closest('tr')!
    }

    it('削除はアプリのダイアログで対象の名前と影響を示し、「削除する」で消す。window.confirm は使わない', async () => {
      const calls = stubList(true)
      const row = await openRow()
      fireEvent.click(within(row).getByRole('button', { name: '削除' }))
      const dialog = await screen.findByRole('alertdialog', { name: 'vCenter の削除' })
      expect(dialog).toHaveTextContent('vCenter「lab」（vc.example.local）を削除しますか？')
      expect(dialog).toHaveTextContent('この操作は元に戻せません。')
      expect(calls).toEqual([])
      await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: '削除する' })))
      await waitFor(() => expect(calls).toEqual([{ method: 'DELETE', url: '/api/vcenters/' + center.id, body: undefined }]))
      expect(globalThis.confirm).not.toHaveBeenCalled()
    })

    it('削除の確認でキャンセルしたら消さない', async () => {
      const calls = stubList(true)
      const row = await openRow()
      fireEvent.click(within(row).getByRole('button', { name: '削除' }))
      const dialog = await screen.findByRole('alertdialog')
      await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' })))
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
      expect(calls).toEqual([])
    })

    it.each([
      [true, '無効にする', 'vCenter「lab」を無効にしますか？', false],
      [false, '有効にする', 'vCenter「lab」を有効にしますか？', true],
    ])('有効: %s の行の「%s」は、同じ操作名の確定ボタンのダイアログで確かめてから切り替える', async (isEnabled, action, text, next) => {
      const calls = stubList(isEnabled)
      const row = await openRow()
      fireEvent.click(within(row).getByRole('button', { name: action }))
      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toHaveTextContent(text)
      await act(async () => fireEvent.click(within(dialog).getByRole('button', { name: action })))
      await waitFor(() => expect(calls).toEqual([{ method: 'PATCH', url: '/api/vcenters/' + center.id, body: { is_enabled: next } }]))
      expect(globalThis.confirm).not.toHaveBeenCalled()
    })
  })

  describe('接続テスト（Issue #502）', () => {
    function stubTest(handler: () => Promise<Response>) {
      const testCalls: string[] = []
      vi.stubGlobal('fetch', vi.fn(async (url: string) => {
        if (url === '/api/inventory/status') return jsonResponse(inventory)
        if (url.endsWith('/test')) { testCalls.push(url); return handler() }
        return jsonResponse([{ ...center, verify_ssl: false }])
      }))
      return testCalls
    }

    it('実行中は「テスト中…」で二重に送らず、成功を行の status に日本語で出す', async () => {
      const alertSpy = vi.fn()
      vi.stubGlobal('alert', alertSpy)
      let resolve!: (r: Response) => void
      const calls = stubTest(() => new Promise((res) => { resolve = res }))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      const row = (await screen.findByText('lab')).closest('tr')!
      const button = within(row).getByRole('button', { name: '接続テスト' })
      fireEvent.click(button)
      fireEvent.click(button)
      expect(button).toHaveTextContent('テスト中…')
      expect(button).toHaveAttribute('aria-disabled', 'true')
      fireEvent.click(button)
      expect(calls).toHaveLength(1)
      await act(async () => {
        resolve(jsonResponse({
          ok: true, product_name: 'VMware vCenter Server', product_version: '8.0.3', api_version: '8.0.3.0',
          instance_uuid: 'x', recommend_ssl_verification: true,
          recommend_ssl_verification_message: '本番環境では SSL 証明書検証（verify_ssl）を有効にすることを推奨します。',
        }))
      })
      const status = within(row).getByRole('status')
      expect(status).toHaveTextContent('接続できました（VMware vCenter Server 8.0.3）')
      expect(status).toHaveTextContent('本番環境では SSL 証明書検証（verify_ssl）を有効にすることを推奨します。')
      expect(status).not.toHaveTextContent('instance_uuid')
      expect(button).toHaveTextContent('接続テスト')
      expect(button).not.toHaveAttribute('aria-disabled')
      expect(alertSpy).not.toHaveBeenCalled()
    })

    it('接続の失敗はサーバの理由を行に出し、画面上部のエラーにしない', async () => {
      stubTest(async () => new Response(JSON.stringify({ detail: 'vCenter に接続できませんでした（https://vc.example.local:443）: 拒否' }), {
        status: 502, headers: { 'Content-Type': 'application/json', 'X-VEA-Error-Code': 'vcenter_connection_failed' },
      }))
      const onError = vi.fn()
      render(<TimeZoneProvider><VCentersPanel onError={onError} /></TimeZoneProvider>)
      const row = (await screen.findByText('lab')).closest('tr')!
      fireEvent.click(within(row).getByRole('button', { name: '接続テスト' }))
      const status = within(row).getByRole('status')
      await waitFor(() => expect(status).toHaveTextContent('vCenter に接続できませんでした（https://vc.example.local:443）: 拒否'))
      expect(status.querySelector('p')).toHaveClass('vcenter-test-result__error')
      expect(onError).not.toHaveBeenCalledWith(expect.any(String))
    })

    it('SSL 検証が有効なら推奨は出さず、失敗の後はボタンが戻る', async () => {
      let n = 0
      stubTest(async () => (++n === 1
        ? jsonResponse({ ok: true, product_name: 'VMware vCenter Server', product_version: '8.0.3' })
        : new Response(JSON.stringify({ detail: { unexpected: true } }), {
            status: 502, headers: { 'Content-Type': 'application/json', 'X-VEA-Error-Code': 'vcenter_connection_failed' },
          })))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      const row = (await screen.findByText('lab')).closest('tr')!
      const button = within(row).getByRole('button', { name: '接続テスト' })
      const status = within(row).getByRole('status')
      fireEvent.click(button)
      await waitFor(() => expect(status).toHaveTextContent('接続できました（VMware vCenter Server 8.0.3）'))
      expect(status.querySelectorAll('p')).toHaveLength(1)
      // 印があっても detail が文字列でなければ汎用の文言にする
      fireEvent.click(button)
      await waitFor(() => expect(status).toHaveTextContent(/^接続テストを実行できませんでした。/))
      expect(button).toHaveTextContent('接続テスト')
      expect(button).not.toHaveAttribute('aria-disabled')
    })

    it('テスト中に設定を保存したら、古い設定での結果は出さない', async () => {
      let resolve!: (r: Response) => void
      vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/inventory/status') return jsonResponse(inventory)
        if (url.endsWith('/test')) return new Promise<Response>((res) => { resolve = res })
        if (init?.method === 'PATCH') return jsonResponse({ ...center, verify_ssl: true })
        return jsonResponse([{ ...center, verify_ssl: false }])
      }))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      let row = (await screen.findByText('lab')).closest('tr')!
      fireEvent.click(within(row).getByRole('button', { name: '接続テスト' }))
      fireEvent.click(within(row).getByRole('button', { name: '編集' }))
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '保存' })) })
      row = (await screen.findByText('lab')).closest('tr')!
      await act(async () => {
        resolve(jsonResponse({ ok: true, product_name: 'VMware vCenter Server', product_version: '8.0.3', recommend_ssl_verification: true }))
      })
      expect(within(row).getByRole('status')).toBeEmptyDOMElement()
      expect(within(row).getByRole('button', { name: '接続テスト' })).not.toHaveAttribute('aria-disabled')
    })

    it('ほかの失敗（印のない 5xx）は汎用の文言で行に出す', async () => {
      stubTest(async () => jsonResponse({ detail: 'Internal Server Error' }, 500))
      render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
      const row = (await screen.findByText('lab')).closest('tr')!
      fireEvent.click(within(row).getByRole('button', { name: '接続テスト' }))
      const status = within(row).getByRole('status')
      await waitFor(() => expect(status).toHaveTextContent(`接続テストを実行できませんでした。${GENERIC_API_ERROR}`))
      expect(status).not.toHaveTextContent('Internal Server Error')
    })
  })

  it('成功も失敗もない接続の収集状態を未収集と表示する', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          ...inventory,
          vcenters: [{
            vcenter_id: center.id, vcenter_name: center.name, is_enabled: true,
            first_success_at: null, last_started_at: null, last_success_at: null,
            last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
            object_count: null, relation_count: null,
          }],
        })
      : jsonResponse([{ ...center, is_enabled: true }])))

    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const relation = within(await screen.findByRole('group', { name: '関係の収集' }))
    expect(await relation.findByText('最後の成功 未収集')).toBeInTheDocument()
    expect(relation.getByText('管理対象 — 件、関係 — 件')).toBeInTheDocument()
    expect(relation.queryByText(/最後の失敗|失敗中|警告/)).not.toBeInTheDocument()
  })

  it.each([
    [null, '失敗中'],
    ['2026-04-24T09:00:00+09:00', '失敗中'],
    ['2026-04-24T00:05:00.123455Z', '失敗中'],
    ['2026-04-24T09:05:00.123456+09:00', null],
    ['2026-04-24T09:05:00.123457+09:00', '過去の失敗'],
    ['2026-04-24T00:10:00Z', '過去の失敗'],
  ])('最後の成功が %s のとき、失敗の表示を %s にする', async (success, label) => {
    const error = 'AttributeError: collector execution failed'
    const zone = 'Asia/Tokyo'
    localStorage.setItem(DISPLAY_TIME_ZONE_STORAGE_KEY, zone)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/inventory/status'
      ? jsonResponse({
          ...inventory,
          vcenters: [{
            vcenter_id: center.id, vcenter_name: center.name, is_enabled: center.is_enabled,
            first_success_at: success, last_started_at: '2026-04-24T00:05:00Z', last_success_at: success,
            last_failure_at: '2026-04-24T00:05:00.123456Z', last_error: error, last_warning: null, last_warning_at: null,
            object_count: null, relation_count: null,
          }],
        })
      : jsonResponse([center])))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const message = await screen.findByText('アプリまたはプラグインの内部エラーの可能性があります。設定を確かめても直らなければ、管理者に連絡してください。（種類: AttributeError）')
    const cell = message.closest('[role=group]')!
    expect(within(cell).getByText('接続が無効のため収集しません')).toBeInTheDocument()
    expect(Boolean(within(cell).queryByText('失敗中'))).toBe(label === '失敗中')
    if (label === '失敗中') {
      expect(cell.textContent?.startsWith('失敗中')).toBe(true)
    }
    const pastFailure = within(cell).queryByText('過去の失敗')
    expect(Boolean(pastFailure)).toBe(label === '過去の失敗')
    if (label === '過去の失敗' && success) {
      expect(pastFailure?.parentElement).toHaveClass('collection-failure--past')
      expect(within(cell).getByText(/この後、/)).toHaveTextContent(`この後、${formatIsoInTimeZone(success, zone)} に成功しています`)
    } else {
      expect(within(cell).queryByText(/この後、/)).not.toBeInTheDocument()
    }
    const summary = within(cell).getByText('詳細')
    expect(summary).toHaveAccessibleName('詳細（lab のエラー）')
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText(error)).toBeInTheDocument()
    expect(within(cell).getAllByText(error)).toEqual([within(details).getByText(error)])
    expect(message).not.toHaveAttribute('title')
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
  })

  it.each([false, true])('読み込み中と、収集状態の行がない場合や API が失敗した場合を区別する（失敗: %s）', async (fails) => {
    let finishStatus!: (response: Response) => void
    const status = new Promise<Response>((resolve) => { finishStatus = resolve })
    vi.stubGlobal('fetch', vi.fn((url: string) =>
      url === '/api/inventory/status' ? status : Promise.resolve(jsonResponse([{ ...center, is_enabled: true }])),
    ))
    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    const cell = (await screen.findByText('読み込み中…')).closest('td')!
    expect(cell).toHaveTextContent(/^読み込み中…$/)
    await act(async () => {
      finishStatus(fails ? jsonResponse({ detail: 'unavailable' }, 500) : jsonResponse(inventory))
    })
    expect(within(cell).getByRole('group', { name: '関係の収集' })).toHaveTextContent(fails ? /^取得できません$/ : /^—$/)
    if (fails) expect(screen.getByRole('note')).toHaveTextContent('関係の収集状態を読み込めませんでした。')
    else expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('登録フォームでHTTPを選ぶとPOST payloadにprotocol=httpが含まれる', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(jsonResponse(inventory))
      .mockResolvedValueOnce(
        jsonResponse({
          id: 'vc-1',
          name: 'lab',
          host: 'vc.example.local',
          protocol: 'http',
          port: 80,
          username: 'admin',
          is_enabled: true,
          verify_ssl: false,
          created_at: '2026-04-24T00:00:00Z',
        }, 201),
      )
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(jsonResponse(inventory))
    vi.stubGlobal('fetch', fetchMock)

    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/api/inventory/status', expect.any(Object))
    })

    fireEvent.change(screen.getByLabelText('表示名'), { target: { value: 'lab' } })
    fireEvent.change(screen.getByLabelText('ホスト'), { target: { value: 'vc.example.local' } })
    fireEvent.change(screen.getByLabelText('プロトコル'), { target: { value: 'http' } })
    fireEvent.change(screen.getByLabelText('ポート'), { target: { value: '80' } })
    fireEvent.change(screen.getByLabelText('ユーザー'), { target: { value: 'admin' } })
    fireEvent.change(screen.getByLabelText('パスワード'), { target: { value: 'secret' } })

    fireEvent.click(screen.getByRole('button', { name: '追加' }))

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/vcenters',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('"protocol":"http"'),
        }),
      )
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/inventory/status')).toHaveLength(2)
    })
  })

  describe('登録フォームの検証', () => {
    const fill = (values: Partial<Record<'表示名' | 'ホスト' | 'ポート' | 'ユーザー' | 'パスワード', string>>) => {
      for (const [label, value] of Object.entries(values)) {
        fireEvent.change(screen.getByLabelText(label), { target: { value } })
      }
    }
    const renderPanel = async (onError = vi.fn(), addResponse?: Response) => {
      const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/inventory/status') return jsonResponse(inventory)
        if (url === '/api/vcenters' && init?.method === 'POST' && addResponse) return addResponse
        return jsonResponse([])
      })
      vi.stubGlobal('fetch', fetchMock)
      render(<TimeZoneProvider><VCentersPanel onError={onError} /></TimeZoneProvider>)
      await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/inventory/status', expect.any(Object)))
      const posted = () => fetchMock.mock.calls.filter(([url, init]) => url === '/api/vcenters' && init?.method === 'POST')
      return { fetchMock, posted }
    }

    it('空のまま追加すると送らずに、必須の 4 欄の下に理由を出し、先頭の欄へフォーカスする', async () => {
      const { posted } = await renderPanel()
      fireEvent.click(screen.getByRole('button', { name: '追加' }))

      expect(posted()).toHaveLength(0)
      for (const label of ['表示名', 'ホスト', 'ユーザー', 'パスワード']) {
        const input = screen.getByLabelText(label)
        expect(input).toHaveAttribute('aria-invalid', 'true')
        expect(input).toHaveAccessibleDescription(`${label}を入力してください。`)
      }
      expect(screen.getByLabelText('ポート')).not.toHaveAttribute('aria-invalid')
      expect(screen.getByLabelText('表示名')).toHaveFocus()
      // ラベルの名前に理由が混ざらない
      expect(screen.getByRole('textbox', { name: '表示名' })).toBeInTheDocument()
    })

    it.each(['99999', '0', ''])('ポートが範囲外（%j）なら日本語の理由を出す', async (port) => {
      const { posted } = await renderPanel()
      fill({ 表示名: 'lab', ホスト: 'vc.example.local', ポート: port, ユーザー: 'admin', パスワード: 'secret' })
      fireEvent.click(screen.getByRole('button', { name: '追加' }))

      expect(posted()).toHaveLength(0)
      expect(screen.getByLabelText('ポート')).toHaveAccessibleDescription('ポートは 1〜65535 の整数で入力してください。')
      expect(screen.getByLabelText('ポート')).toHaveFocus()
    })

    it('パスワードは空白だけでも送る（サーバと同じく文字として扱う）', async () => {
      const { posted } = await renderPanel()
      fill({ 表示名: 'lab', ホスト: 'vc.example.local', ユーザー: 'admin', パスワード: '   ' })
      fireEvent.click(screen.getByRole('button', { name: '追加' }))
      await waitFor(() => expect(posted()).toHaveLength(1))
    })

    it('欄を直すとその欄の理由だけを消す', async () => {
      await renderPanel()
      fireEvent.click(screen.getByRole('button', { name: '追加' }))
      fill({ 表示名: 'lab' })

      expect(screen.getByLabelText('表示名')).not.toHaveAttribute('aria-invalid')
      expect(screen.queryByText('表示名を入力してください。')).not.toBeInTheDocument()
      expect(screen.getByLabelText('ホスト')).toHaveAttribute('aria-invalid', 'true')
    })

    it('サーバの検証エラーを対応する欄の下に出し、欄の無い項目は帯に出す（JSON を出さない）', async () => {
      const onError = vi.fn()
      await renderPanel(onError, jsonResponse({
        detail: [
          { type: 'string_too_long', loc: ['body', 'name'], msg: 'String should have at most 255 characters', ctx: { max_length: 255 } },
          { type: 'value_error', loc: ['body', 'host'], msg: 'Value error, ホストは、ホスト名か公開の IP アドレスで入力してください。' },
          { type: 'literal_error', loc: ['body', 'protocol'], msg: "Input should be 'https' or 'http'" },
        ],
      }, 422))
      fill({ 表示名: 'lab', ホスト: 'bad host', ユーザー: 'admin', パスワード: 'secret' })
      fireEvent.click(screen.getByRole('button', { name: '追加' }))

      await waitFor(() => expect(screen.getByLabelText('表示名')).toHaveAccessibleDescription('255 文字以内で入力してください'))
      expect(screen.getByLabelText('ホスト')).toHaveAccessibleDescription('ホストは、ホスト名か公開の IP アドレスで入力してください。')
      expect(onError).toHaveBeenLastCalledWith('プロトコル: 選択肢から選んでください')
      expect(onError.mock.calls.flat().join('')).not.toMatch(/detail|loc/)
    })

    it('400 の理由（名前解決できないなど）はそのまま帯に出す', async () => {
      const onError = vi.fn()
      const detail = 'ホスト名「audit-demo.invalid」を名前解決できませんでした。ホスト名の綴りと、サーバーの DNS の設定を確認してください。'
      await renderPanel(onError, jsonResponse({ detail }, 400))
      fill({ 表示名: 'lab', ホスト: 'audit-demo.invalid', ユーザー: 'admin', パスワード: 'secret' })
      fireEvent.click(screen.getByRole('button', { name: '追加' }))

      await waitFor(() => expect(onError).toHaveBeenLastCalledWith(detail))
    })
  })

  it('編集行のプロトコル・ホスト・ポートに endpoint 編集用クラスが付く', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      url === '/api/inventory/status' ? jsonResponse(inventory) : jsonResponse([center]),
    ))

    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    fireEvent.click(await screen.findByRole('button', { name: '編集' }))

    const endpoint = document.querySelector('.vcenter-endpoint-edit')
    expect(endpoint).toBeTruthy()
    const edit = within(endpoint as HTMLElement)
    expect(edit.getByLabelText('プロトコル')).toHaveClass('vcenter-endpoint-edit__protocol')
    const hostRow = endpoint!.querySelector('.vcenter-endpoint-edit__host-row')
    expect(hostRow).toBeTruthy()
    expect(within(hostRow as HTMLElement).getByLabelText('ホスト')).toHaveClass('vcenter-endpoint-edit__host')
    expect(within(hostRow as HTMLElement).getByLabelText('ポート')).toHaveClass('vcenter-endpoint-edit__port')
  })

  it('編集中は収集の状態の列を隠し、ユーザーとパスワードを広くする', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      url === '/api/inventory/status' ? jsonResponse(inventory) : jsonResponse([center]),
    ))

    render(<TimeZoneProvider><VCentersPanel onError={vi.fn()} /></TimeZoneProvider>)
    expect(await screen.findByRole('columnheader', { name: '収集の状態' })).toBeInTheDocument()
    // 欄は vCenter の一覧（行）の取得のあとに出る。列の見出しより遅れることがある（Issue #479）。
    expect(await screen.findByRole('group', { name: '関係の収集' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '編集' }))
    expect(screen.queryByRole('columnheader', { name: '収集の状態' })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: '関係の収集' })).not.toBeInTheDocument()
    const credentials = document.querySelector('.vcenter-credentials-edit')
    expect(credentials).toBeTruthy()
    expect(within(credentials as HTMLElement).getByLabelText('ユーザー')).toBeInTheDocument()
    expect(within(credentials as HTMLElement).getByLabelText('パスワード')).toBeInTheDocument()
  })
})
