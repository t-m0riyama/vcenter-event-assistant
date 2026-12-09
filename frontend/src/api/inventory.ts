import { apiGet } from '../api'
import {
  inventoryConfigDiffResponseSchema,
  inventoryImpactResponseSchema,
  inventoryStatusResponseSchema,
  inventoryTopVmsResponseSchema,
  storageDeviceLookupResponseSchema,
  storageMountsResponseSchema,
  type StorageDeviceLookupResponse,
  type StorageMountsResponse,
  type InventoryTopVmsResponse,
  type InventoryConfigDiffResponse,
  type InventoryImpactResponse,
  type InventoryStatusResponse,
} from './schemas'

export async function getInventoryImpact(query: {
  vcenter_id: string
  entity_moid: string
  at: string
  from: string
  to: string
}, signal?: AbortSignal): Promise<InventoryImpactResponse> {
  const raw = await apiGet<unknown>(`/api/inventory/impact?${new URLSearchParams(query)}`, signal)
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

/** ホスト（host_moid）かデータストア（datastore_moid）のマウントの状態と、期間中の変化（Issue #562）。 */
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
