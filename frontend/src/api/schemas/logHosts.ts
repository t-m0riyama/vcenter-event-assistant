import { z } from 'zod'

/** ログのホストの表記と、インベントリの ESXi ホストの対応（Issue #569）。`GET /api/log-hosts` の応答。 */
const inventoryHostSchema = z.object({ host_moid: z.string(), host_name: z.string() })

const logHostSchema = z.object({
  host: z.string(),
  link: inventoryHostSchema.extend({
    id: z.string(), revision: z.string(), vcenter_id: z.string(), host: z.string(),
  }).nullable(),
  link_status: z.enum(['ambiguous', 'vcenter_log', 'instance_changed', 'host_missing', 'unverified', 'ok']).nullable(),
  ambiguous: z.boolean(),
  candidates: z.array(inventoryHostSchema.extend({ match: z.enum(['inventory_host', 'name', 'short_name']) })),
})

const vcenterLogHostsSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  inventory_synced: z.boolean(),
  inventory_hosts: z.array(inventoryHostSchema),
  hosts: z.array(logHostSchema),
  /** 上限で省いた表記を含む数。 */
  hosts_total: z.number().int(),
})

export const logHostListSchema = z.object({
  settings_readable: z.boolean(),
  unreadable_collectors: z.array(z.string()),
  vcenters: z.array(vcenterLogHostsSchema),
})

export type InventoryHost = z.infer<typeof inventoryHostSchema>
export type LogHost = z.infer<typeof logHostSchema>
export type LogHostLink = NonNullable<LogHost['link']>
export type LogHostLinkStatus = NonNullable<LogHost['link_status']>
export type VCenterLogHosts = z.infer<typeof vcenterLogHostsSchema>
export type LogHostList = z.infer<typeof logHostListSchema>
