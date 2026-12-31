import { z } from 'zod'

import { isoOffsetDateTimeSchema } from './base'

const inventoryTargetSchema = z.object({
  moid: z.string(),
  entity_type: z.string().nullable(),
  name: z.string(),
})

const countSchema = z.number().int().nonnegative()
const observationSchema = isoOffsetDateTimeSchema.nullable()

export const inventoryImpactResponseSchema = z.object({
  target: inventoryTargetSchema,
  at: isoOffsetDateTimeSchema,
  status: z.enum(['unsupported_type', 'not_recorded', 'unknown_target', 'absent_at_time', 'stale', 'ok']),
  recorded_since: observationSchema,
  last_success_at: observationSchema,
  observed_before: observationSchema,
  observed_after: observationSchema,
  groups: z.array(z.object({
    relation: z.enum(['cluster', 'hosts', 'vms', 'datastores', 'networks']),
    items: z.array(inventoryTargetSchema.extend({ removed: z.boolean() })),
    total: countSchema,
  })),
  changes: z.object({
    items: z.array(z.object({
      kind: z.string(),
      other: inventoryTargetSchema,
      at: isoOffsetDateTimeSchema,
      action: z.enum(['opened', 'closed']),
    })),
    total: countSchema,
  }).nullish(),
  /**
   * データストアに載っている LUN（Issue #562 の PR G）。データストア・ホスト・VM が起点のときだけ返る。
   * `groups` に入れないのは、`relation` の値を固定している古い画面が応答全体を読めなくなるため。
   */
  luns: z.object({
    status: z.enum(['ok', 'stale', 'not_recorded']),
    recorded_since: observationSchema,
    last_success_at: observationSchema,
    items: z.array(z.object({
      element: z.string(),
      device_id: z.string(),
      host_moid: z.string().nullable(),
      host_name: z.string().nullable(),
    })),
    total: countSchema,
  }).nullish(),
})

const hostPeakSchema = z.object({
  metric_key: z.string(),
  peak_value: z.number(),
  peak_at_utc: isoOffsetDateTimeSchema,
})

export const inventoryTopVmsResponseSchema = z.object({
  host_moid: z.string(),
  is_host: z.boolean(),
  host_peaks: z.array(hostPeakSchema),
  metrics: z.array(z.object({
    metric_key: z.string(),
    vms: z.array(hostPeakSchema.omit({ metric_key: true }).extend({
      vm_moid: z.string(),
      name: z.string(),
      points: countSchema,
    })),
  })),
})

export type InventoryTopVmsResponse = z.infer<typeof inventoryTopVmsResponseSchema>

export const timelineConfigDiffSchema = z.object({
  id: z.number().int(),
  // 対象が入る前に保存したカードの差分も読み込む。
  vcenter_id: z.guid().nullish(),
  entity_moid: z.string().nullish(),
  entity_name: z.string().nullish(),
  category: z.string(),
  category_label: z.string(),
  element: z.string().nullable(),
  element_label: z.string().nullable(),
  attribute: z.string().nullable(),
  attribute_label: z.string().nullable(),
  old_value: z.json(),
  new_value: z.json(),
  truncated: z.boolean(),
  changed_after: isoOffsetDateTimeSchema,
  observed_at: isoOffsetDateTimeSchema,
})

export const inventoryConfigDiffResponseSchema = z.object({
  target: inventoryTargetSchema,
  // どの記録の状態か（Issue #567）。無い応答（古いサーバー）も読む。
  source: z.enum(['config', 'dvs']).optional(),
  status: z.enum(['disabled', 'not_recorded', 'ok']),
  disabled_by: z.string().nullable().optional(),
  last_failure_at: observationSchema.optional(),
  first_success_at: observationSchema.default(null),
  recorded_since: observationSchema,
  last_success_at: observationSchema,
  items: z.array(timelineConfigDiffSchema),
  total: countSchema,
})

export type TimelineConfigDiff = z.infer<typeof timelineConfigDiffSchema>
export type InventoryConfigDiffResponse = z.infer<typeof inventoryConfigDiffResponseSchema>

const inventoryVCenterStatusSchema = z.object({
  vcenter_id: z.guid(),
  vcenter_name: z.string(),
  is_enabled: z.boolean(),
  first_success_at: observationSchema,
  last_started_at: observationSchema,
  last_success_at: observationSchema,
  last_failure_at: observationSchema,
  last_error: z.string().nullable(),
  last_warning: z.string().nullable(),
  last_warning_at: observationSchema,
  object_count: countSchema.nullable(),
  relation_count: countSchema.nullable(),
  config_first_success_at: observationSchema.optional(),
  config_last_started_at: observationSchema.optional(),
  config_last_success_at: observationSchema.optional(),
  config_last_failure_at: observationSchema.optional(),
  config_last_error: z.string().nullable().optional(),
  config_last_warning: z.string().nullable().optional(),
  config_last_warning_at: observationSchema.optional(),
  config_object_count: countSchema.nullable().optional(),
  config_deferred_count: countSchema.nullable().optional(),
  // 分散スイッチの構成の読み取り（Issue #567）。項目の無い古い応答も読む。
  config_dvs_has_targets: z.boolean().nullable().optional(),
  config_dvs_first_success_at: observationSchema.optional(),
  config_dvs_last_started_at: observationSchema.optional(),
  config_dvs_last_success_at: observationSchema.optional(),
  config_dvs_last_failure_at: observationSchema.optional(),
  config_dvs_last_error: z.string().nullable().optional(),
  config_dvs_last_warning: z.string().nullable().optional(),
  config_dvs_last_warning_at: observationSchema.optional(),
  config_dvs_object_count: countSchema.nullable().optional(),
  // 状態の読み取り（Issue #564）。項目の無い古い応答も読む。
  state_first_success_at: observationSchema.optional(),
  state_last_started_at: observationSchema.optional(),
  state_last_success_at: observationSchema.optional(),
  state_last_failure_at: observationSchema.optional(),
  state_last_error: z.string().nullable().optional(),
  state_last_warning: z.string().nullable().optional(),
  state_last_warning_at: observationSchema.optional(),
  state_object_count: countSchema.nullable().optional(),
  // 物理 NIC のリンクの読み取り（Issue #567）。項目の無い古い応答も読む。
  state_pnic_first_success_at: observationSchema.optional(),
  state_pnic_last_started_at: observationSchema.optional(),
  state_pnic_last_success_at: observationSchema.optional(),
  state_pnic_last_failure_at: observationSchema.optional(),
  state_pnic_last_error: z.string().nullable().optional(),
  state_pnic_last_warning: z.string().nullable().optional(),
  state_pnic_last_warning_at: observationSchema.optional(),
  state_pnic_object_count: countSchema.nullable().optional(),
  // マウントの記録と、データストアと LUN の対応の記録（Issue #562）。項目の無い古い応答も読む。
  mount_first_success_at: observationSchema.optional(),
  mount_last_started_at: observationSchema.optional(),
  mount_last_success_at: observationSchema.optional(),
  mount_last_failure_at: observationSchema.optional(),
  mount_last_error: z.string().nullable().optional(),
  mount_last_warning: z.string().nullable().optional(),
  mount_last_warning_at: observationSchema.optional(),
  mount_object_count: countSchema.nullable().optional(),
  mapping_first_success_at: observationSchema.optional(),
  mapping_last_started_at: observationSchema.optional(),
  mapping_last_success_at: observationSchema.optional(),
  mapping_last_failure_at: observationSchema.optional(),
  mapping_last_error: z.string().nullable().optional(),
  mapping_last_warning: z.string().nullable().optional(),
  mapping_last_warning_at: observationSchema.optional(),
  mapping_object_count: countSchema.nullable().optional(),
})

export const inventoryStatusResponseSchema = z.object({
  enabled: z.boolean(),
  config_enabled: z.boolean(),
  // 無い応答（古いサーバー）では、状態の読み取りの表示を出さない。
  state_enabled: z.boolean().optional(),
  // 無い応答（古いサーバー）では、物理 NIC の読み取りの表示を出さない（Issue #567）。
  pnic_enabled: z.boolean().optional(),
  dvs_enabled: z.boolean().optional(),
  // 無い応答（古いサーバー）では、マウントと対応の記録の表示を出さない（Issue #562）。
  mount_enabled: z.boolean().optional(),
  mapping_enabled: z.boolean().optional(),
  interval_seconds: z.number().int(),
  timeout_seconds: z.number().int(),
  vcenters: z.array(inventoryVCenterStatusSchema),
})

export type InventoryImpactResponse = z.infer<typeof inventoryImpactResponseSchema>
export type InventoryVCenterStatus = z.infer<typeof inventoryVCenterStatusSchema>
export type InventoryStatusResponse = z.infer<typeof inventoryStatusResponseSchema>

/** VM とホストの状態の API（Issue #564）。画面は Issue #553 の詳細画面で使う。 */
const entityStateRecordingSchema = z.object({
  status: z.enum(['disabled', 'not_recorded', 'ok']),
  first_success_at: observationSchema,
  last_started_at: observationSchema,
  last_success_at: observationSchema,
  last_failure_at: observationSchema,
  last_error: z.string().nullable(),
  last_warning: z.string().nullable(),
  last_warning_at: observationSchema,
})

export const entityStatesResponseSchema = entityStateRecordingSchema.extend({
  target: inventoryTargetSchema,
  items: z.array(z.object({
    key: z.string(),
    key_label: z.string(),
    element: z.string(),
    value: z.json(),
    truncated: z.boolean(),
    verified_at: isoOffsetDateTimeSchema,
    carried_over: z.boolean(),
  })),
})

export const entityStateChangesResponseSchema = entityStateRecordingSchema.extend({
  target: inventoryTargetSchema,
  recorded_since: observationSchema,
  items: z.array(z.object({
    id: z.number().int(),
    vcenter_id: z.guid(),
    entity_moid: z.string(),
    entity_type: z.string(),
    entity_name: z.string(),
    key: z.string(),
    key_label: z.string(),
    element: z.string(),
    kind: z.enum(['change', 'reboot', 'removed', 'summary']),
    old_value: z.json(),
    new_value: z.json(),
    truncated: z.boolean(),
    occurred_at: observationSchema,
    changed_after: isoOffsetDateTimeSchema,
    observed_at: isoOffsetDateTimeSchema,
  })),
  total: countSchema,
  next_cursor: z.string().nullable(),
})

const attentionReasonSchema = z.enum(['tools_not_running', 'tools_not_installed', 'heartbeat_red', 'snapshot_old'])

export const vmAttentionResponseSchema = entityStateRecordingSchema.extend({
  snapshot_age_days: z.number().int().positive(),
  counts: z.record(attentionReasonSchema, countSchema),
  items: z.array(z.object({
    vcenter_id: z.guid(),
    entity_moid: z.string(),
    entity_name: z.string(),
    reasons: z.array(attentionReasonSchema),
    power_state: z.string().nullable(),
    tools_running: z.string().nullable(),
    tools_version: z.string().nullable(),
    heartbeat_status: z.string().nullable(),
    snapshot_count: countSchema.nullable(),
    snapshot_oldest_created_at: z.string().nullable(),
    verified_at: isoOffsetDateTimeSchema,
    carried_over: z.boolean(),
  })),
  total: countSchema,
  next_cursor: z.string().nullable(),
})

/** ホストかデータストアのマウントの状態と変化（Issue #562 の PR F1a）。 */
export const storageMountsResponseSchema = entityStateRecordingSchema.extend({
  target: inventoryTargetSchema,
  recorded_since: observationSchema,
  mounts: z.array(z.object({
    host_moid: z.string(),
    host_name: z.string(),
    datastore_moid: z.string(),
    datastore_name: z.string(),
    datastore_type: z.string().nullable(),
    mounted: z.boolean().nullable(),
    accessible: z.boolean().nullable(),
    inaccessible_reason: z.string().nullable(),
    verified_at: isoOffsetDateTimeSchema,
    carried_over: z.boolean(),
  })),
  mounts_total: countSchema,
  changes: z.array(z.object({
    id: z.number().int(),
    host_moid: z.string(),
    host_name: z.string(),
    datastore_moid: z.string(),
    datastore_name: z.string(),
    kind: z.enum(['change', 'reboot', 'removed', 'summary']),
    old_value: z.json(),
    new_value: z.json(),
    truncated: z.boolean(),
    changed_after: isoOffsetDateTimeSchema,
    observed_at: isoOffsetDateTimeSchema,
  })),
  changes_total: countSchema,
})

/**
 * ホストのパスと LUN（Issue #562 の PR F2）。パスの名前は vmhbaN:CN:TN:LN の形のものだけが返る（ほかの形は
 * API が返さずに数える）。full_read_at は LUN とパスの一覧（full）の時刻、paths_verified_at はパスの状態を最後に
 * 確かめた時刻（light はパスの状態だけを確かめる）。
 */
export const storagePathsResponseSchema = entityStateRecordingSchema.extend({
  target: inventoryTargetSchema,
  recorded_since: observationSchema,
  full_interval_seconds: countSchema,
  full_read_at: observationSchema,
  full_status: z.enum(['ok', 'delayed', 'skipped', 'not_read']),
  paths_verified_at: observationSchema,
  luns: z.array(z.object({
    device_id: z.string(),
    host_scoped: z.boolean(),
    operational: z.array(z.string()).nullable(),
    policy: z.string().nullable(),
    path_count: z.number().int().nullable(),
    path_states: z.record(z.string(), countSchema),
    verified_at: isoOffsetDateTimeSchema,
  })),
  luns_total: countSchema,
  paths_total: countSchema,
  hidden_path_names: countSchema,
  hidden_luns: countSchema,
  changes: z.array(z.object({
    id: z.number().int(),
    key: z.enum(['path', 'lun']),
    kind: z.enum(['change', 'reboot', 'removed', 'summary']),
    path_name: z.string().nullable(),
    adapter: z.string().nullable(),
    device_id: z.string().nullable(),
    host_scoped: z.boolean(),
    old_value: z.json(),
    new_value: z.json(),
    truncated: z.boolean(),
    changed_after: isoOffsetDateTimeSchema,
    observed_at: isoOffsetDateTimeSchema,
  })),
  changes_total: countSchema,
  hidden_change_names: countSchema,
  hidden_change_devices: countSchema,
  /** 一度に消えた要素がこの数を超えると、要約の 1 行にまとめる。 */
  summary_over: countSchema,
})

export type StorageMountsResponse = z.infer<typeof storageMountsResponseSchema>
export type StoragePathsResponse = z.infer<typeof storagePathsResponseSchema>
export type StoragePathChange = StoragePathsResponse['changes'][number]
export type StorageMountChange = StorageMountsResponse['changes'][number]

export type EntityStatesResponse = z.infer<typeof entityStatesResponseSchema>
export type EntityStateChangesResponse = z.infer<typeof entityStateChangesResponseSchema>
export type VmAttentionResponse = z.infer<typeof vmAttentionResponseSchema>

/**
 * PDL の照会（Issue #562 の PR D の API。画面は PR F1b）。時点 `at` に、デバイスが載っていたデータストアと、
 * それを使う VM。`vms` は `datastore_status` が `ok`・`stale` のときだけ意味を持つ。
 */
export const storageDeviceLookupResponseSchema = z.object({
  vcenter_id: z.string(),
  device_id: z.string(),
  host_moid: z.string().nullable(),
  at: isoOffsetDateTimeSchema,
  datastore_status: z.enum(['ok', 'stale', 'not_recorded', 'unknown_device', 'host_required']),
  datastores_recorded_since: observationSchema,
  datastores_last_success_at: observationSchema,
  datastores: z.array(z.object({
    moid: z.string(),
    name: z.string().nullable(),
    scope: z.enum(['shared', 'local']),
    valid_from: isoOffsetDateTimeSchema,
    valid_to: observationSchema,
  })),
  vm_status: z.enum(['ok', 'stale', 'not_recorded']),
  vms_recorded_since: observationSchema,
  vms: z.object({
    items: z.array(z.object({ moid: z.string(), name: z.string().nullable() })),
    total: countSchema,
  }),
})
export type StorageDeviceLookupResponse = z.infer<typeof storageDeviceLookupResponseSchema>
