/**
 * @vitest-environment happy-dom
 */
import { cleanup, render, screen, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

import { apiGet } from '../../api'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { DVS_DIFFS_RESTARTED_NOTE, DVS_UNVERIFIED_NOTE } from './configDiffTargets'
import { TimelineConfigDiffSection } from './TimelineConfigDiffSection'

vi.mock('../../api', async (importOriginal) => ({ ...await importOriginal<typeof import('../../api')>(), apiGet: vi.fn() }))

const VC = '11111111-1111-4111-8111-111111111111'
const NONE = 'この期間に観測した構成の差分はありません'
const BEFORE = '2026-12-08T00:00:00Z'
const AFTER = '2026-12-09T05:00:00Z'
const vlan = {
  id: 1, vcenter_id: VC, entity_moid: 'dvportgroup-1', entity_name: 'dvpg-app', category: 'dvs_portgroup', category_label: '分散ポートグループ',
  element: null, element_label: null, attribute: 'vlan', attribute_label: 'VLAN', old_value: 'DVS の既定に従う', new_value: '20',
  truncated: false, changed_after: '2026-12-09T01:00:00Z', observed_at: '2026-12-09T01:10:00Z',
}
const DVPG = { moid: 'dvportgroup-1', entity_type: 'DistributedVirtualPortgroup', name: 'dvpg-app' }
const DVS = { moid: 'dvs-1', entity_type: 'VmwareDistributedVirtualSwitch', name: 'dvs-app' }

async function renderSection(overrides: Record<string, unknown>) {
  vi.mocked(apiGet).mockResolvedValue({
    target: DVPG, source: 'dvs', status: 'ok', disabled_by: null, first_success_at: '2026-12-09T00:30:00Z',
    recorded_since: '2026-12-09T00:30:00Z', last_success_at: AFTER, last_failure_at: null, items: [], total: 0, ...overrides,
  })
  render(<TimelineConfigDiffSection
    query={{ vcenter_id: VC, entity_moid: 'x', from: '2026-12-09T00:00:00Z', to: '2026-12-09T06:00:00Z' }}
    timeZone="UTC" showingSaved={false}
  />)
  const region = within(screen.getByRole('region', { name: '構成の差分' }))
  await region.findByText((overrides.target as typeof DVPG | undefined)?.name ?? DVPG.name)
  return region
}

beforeEach(() => { vi.resetAllMocks() })

it.each([
  ['データストア', 'Datastore', 'この種類（データストア）の構成の差分は記録していません。'],
  ['標準のネットワーク', 'Network', 'この種類（標準のネットワーク）の構成の差分は記録していません。'],
  ['NSX のネットワーク', 'OpaqueNetwork', 'この種類（NSX のネットワーク）の構成の差分は記録していません。'],
  ['ほかの種類', 'Folder', 'この種類の構成の差分は記録していません。'],
])('記録していない種類（%s）では、記録の状態によらず、差分が無いとも設定を見るようにとも書かない', async (_name, entityType, text) => {
  for (const status of ['ok', 'not_recorded', 'disabled'] as const) {
    const region = await renderSection({ target: { moid: 'x', entity_type: entityType, name: 'x' }, source: 'config', status })
    expect(region.getByRole('status').textContent).toBe(text)
    expect(region.queryByText(NONE)).not.toBeInTheDocument()
    expect(region.queryByText(/^記録は/)).not.toBeInTheDocument()
    expect(region.queryByRole('link')).not.toBeInTheDocument()
    cleanup()
  }
})

it('構成の記録に見つからない対象では、差分が無いとも、記録の始まりも書かない', async () => {
  const region = await renderSection({ target: { moid: 'x', entity_type: null, name: 'x' }, source: 'config' })
  expect(region.getByRole('status').textContent).toBe('この対象は構成の記録に見つからないため、構成の差分を記録しているかを言えません。')
  expect(region.queryByText(NONE)).not.toBeInTheDocument()
  expect(region.queryByText(/^記録は/)).not.toBeInTheDocument()
})

const STATES: [string, Record<string, unknown>, string][] = [
  ['無効', { status: 'disabled', disabled_by: 'INVENTORY_CONFIG_DVS_ENABLED', first_success_at: null, recorded_since: null, last_success_at: null }, '分散スイッチの構成の記録は無効です（INVENTORY_CONFIG_DVS_ENABLED）。'],
  ['一度も読めていない', { status: 'not_recorded', first_success_at: null, recorded_since: null, last_success_at: null, last_failure_at: AFTER },
    'まだ分散スイッチの構成を読み取っていません。'],
  ['失敗中', { last_success_at: BEFORE, last_failure_at: AFTER },
    `分散スイッチの構成を読めていません。最後に読めたのは ${formatIsoInTimeZone(BEFORE, 'UTC')} です。`],
]
it.each([['DVPG', DVPG], ['種類の分かる DVS', DVS]].flatMap(([kind, target]) => STATES.map(([state, overrides, text]) =>
  [kind, state, { target, ...overrides }, text] as [string, string, Record<string, unknown>, string])))(
  '%s が%sのとき、0 件でも差分が無いと書かない', async (_kind, state, overrides, text) => {
    const region = await renderSection(overrides)
    expect(region.getByRole('status').textContent).toBe(text)
    expect(region.queryByText(NONE)).not.toBeInTheDocument()
    expect(region.queryAllByRole('link', { name: '設定の vCenter 一覧' })).toHaveLength(state === '一度も読めていない' ? 1 : 0)
    // 値も「差分はありません」も出していないので、見比べる相手が無い
    expect(region.queryByText(DVS_UNVERIFIED_NOTE)).not.toBeInTheDocument()
    expect(region.queryByText(DVS_DIFFS_RESTARTED_NOTE)).not.toBeInTheDocument()
  },
)

it.each([['DVPG', DVPG], ['種類の分かる DVS', DVS]])('%s が記録中で 0 件なら、差分が無いことと記録の始まりを書く', async (_kind, target) => {
  const region = await renderSection({ target })
  expect(region.getByRole('status').textContent).toBe(NONE)
  expect(region.getByText(/^記録は/)).toBeInTheDocument()
  // 差分が無いことも、確かめていない読み方に依る
  expect(region.getByText(DVS_UNVERIFIED_NOTE)).toBeInTheDocument()
})

it('継承の文と、実機で確かめていないことを出す。片方の値が切り詰められた行でも同じ', async () => {
  const cut = { ...vlan, id: 2, attribute_label: '長い VLAN', old_value: '"DVS の既定に従う"', new_value: '"1-3, 5-', truncated: true }
  const region = await renderSection({ items: [vlan, cut], total: 2 })
  expect(region.getByText('分散ポートグループ・VLAN: DVS の既定に従う → 20')).toBeInTheDocument()
  expect(region.getByText(/長い VLAN: DVS の既定に従う → 1-3, 5-（一部を省略）/)).toBeInTheDocument()
  expect(region.getByText(DVS_UNVERIFIED_NOTE)).toBeInTheDocument()
  expect(region.queryByText(DVS_DIFFS_RESTARTED_NOTE)).not.toBeInTheDocument()
})

it.each([
  ['作り直した後にまだ読めていない', { status: 'not_recorded' }],
  ['作り直した後に無効にした', { status: 'disabled', disabled_by: 'INVENTORY_CONFIG_DVS_ENABLED' }],
])('分散スイッチの記録の始まりが空で差分があれば、記録をやり直す前の値だと書く（%s）', async (_name, overrides) => {
  const region = await renderSection({ items: [vlan], total: 1, first_success_at: null, recorded_since: null, last_success_at: null, ...overrides })
  expect(region.getByText(DVS_DIFFS_RESTARTED_NOTE)).toBeInTheDocument()
  expect(region.getByText(DVS_UNVERIFIED_NOTE)).toBeInTheDocument()
})

it('失敗中でも、残っている差分には、実機で確かめていないことを出す', async () => {
  const region = await renderSection({ items: [vlan], total: 1, last_success_at: BEFORE, last_failure_at: AFTER })
  expect(region.getByText(DVS_UNVERIFIED_NOTE)).toBeInTheDocument()
})

it('ホストの差分には、分散スイッチの注記を付けない', async () => {
  const region = await renderSection({
    target: { moid: 'x', entity_type: 'HostSystem', name: 'esx-01' }, source: 'config', status: 'not_recorded', first_success_at: null,
    recorded_since: null, items: [{ ...vlan, category: 'host_portgroup', category_label: '標準ポートグループ' }], total: 1,
  })
  expect(region.queryByText(DVS_UNVERIFIED_NOTE)).not.toBeInTheDocument()
  expect(region.queryByText(DVS_DIFFS_RESTARTED_NOTE)).not.toBeInTheDocument()
})
