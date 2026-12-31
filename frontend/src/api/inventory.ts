import { apiGet } from '../api'
import {
  entityStateChangesResponseSchema,
  entityStatesResponseSchema,
  inventoryConfigDiffResponseSchema,
  inventoryImpactResponseSchema,
  inventoryStatusResponseSchema,
  inventoryTopVmsResponseSchema,
  storageDeviceLookupResponseSchema,
  storageMountsResponseSchema,
  storagePathsResponseSchema,
  type StorageDeviceLookupResponse,
  type StorageMountsResponse,
  type StoragePathsResponse,
  type InventoryTopVmsResponse,
  type InventoryConfigDiffResponse,
  type InventoryImpactResponse,
  type InventoryStatusResponse,
  type EntityStateChangesResponse,
  type EntityStatesResponse,
} from './schemas'

/**
 * 対象の影響範囲。`at` を省くと今（サーバーの上限）の関係を返す（対象の詳細画面）。`from`・`to` を渡すと期間中の変化も返す。
 */
export async function getInventoryImpact(query: {
  vcenter_id: string
  entity_moid: string
  at?: string
  from?: string
  to?: string
}, signal?: AbortSignal): Promise<InventoryImpactResponse> {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) if (value !== undefined) params.set(name, value)
  const raw = await apiGet<unknown>(`/api/inventory/impact?${params}`, signal)
  return inventoryImpactResponseSchema.parse(raw)
}

export async function getInventoryTopVms(query: {
  vcenter_id: string
  host_moid: string
  from: string
  to: string
}, signal?: AbortSignal): Promise<InventoryTopVmsResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/top-vms?${new URLSearchParams(query)}`, signal)
  return inventoryTopVmsResponseSchema.parse(raw)
}

export type InventoryConfigDiffQuery = {
  vcenter_id: string
  entity_moid: string
  from: string
  to: string
}

export async function getInventoryConfigDiffs(
  query: InventoryConfigDiffQuery, signal?: AbortSignal,
): Promise<InventoryConfigDiffResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/config-diffs?${new URLSearchParams(query)}`, signal)
  return inventoryConfigDiffResponseSchema.parse(raw)
}

export async function getInventoryStatus(): Promise<InventoryStatusResponse> {
  const raw = await apiGet<unknown>('/api/inventory/status')
  return inventoryStatusResponseSchema.parse(raw)
}

/**
 * 対象の記録した今の状態（Issue #564）。`key` を省くと要素の無いキーだけ。`element` は `key` と一緒のときだけ渡せる
 * （ホストの詳細画面が `ServiceInstance` の `vcenter.license` から、そのホストの割り当てだけを読む）。
 */
export async function getEntityStates(query: {
  vcenter_id: string
  entity_moid: string
  key?: string
  element?: string
}, signal?: AbortSignal): Promise<EntityStatesResponse> {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) if (value !== undefined) params.set(name, value)
  const raw = await apiGet<unknown>(`/api/inventory/entity-states?${params}`, signal)
  return entityStatesResponseSchema.parse(raw)
}

/** 期間に重なる状態の変化（新しい順に 200 件まで。続きは読まない）。`key` を渡すとそのキーの変化だけ。 */
export async function getEntityStateChanges(query: {
  vcenter_id: string
  entity_moid: string
  from: string
  to: string
  key?: string
}, signal?: AbortSignal): Promise<EntityStateChangesResponse> {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) if (value !== undefined) params.set(name, value)
  const raw = await apiGet<unknown>(`/api/inventory/entity-state-changes?${params}`, signal)
  return entityStateChangesResponseSchema.parse(raw)
}

/** ホスト（host_moid）かデータストア（datastore_moid）のマウントの状態と、期間中の変化（Issue #562）。 */
/** ホストのパスと LUN の今の値と、期間中の変化（Issue #562 の PR F2）。 */
export async function getStoragePaths(
  query: { vcenter_id: string; host_moid: string; from: string; to: string },
  signal?: AbortSignal,
): Promise<StoragePathsResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/storage/paths?${new URLSearchParams(query)}`, signal)
  return storagePathsResponseSchema.parse(raw)
}

export async function getStorageMounts(
  query: { vcenter_id: string; from: string; to: string } & ({ host_moid: string } | { datastore_moid: string }),
  signal?: AbortSignal,
): Promise<StorageMountsResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/storage/mounts?${new URLSearchParams(query)}`, signal)
  return storageMountsResponseSchema.parse(raw)
}

/** PDL の照会（Issue #562）。検知のデバイス ID と時点から、データストアと VM を引く。host_moid は検知のホスト。 */
export async function getStorageDeviceLookup(
  query: { vcenter_id: string; device_id: string; at: string; host_moid?: string },
  signal?: AbortSignal,
): Promise<StorageDeviceLookupResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/storage/device-lookup?${new URLSearchParams(query)}`, signal)
  return storageDeviceLookupResponseSchema.parse(raw)
}
