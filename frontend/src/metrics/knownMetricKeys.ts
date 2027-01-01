/**
 * Metric keys the backend collector can emit (including quickStats + PerformanceManager + Datastore).
 * Merged with {@link GET /api/metrics/keys} so the graph tab can target series before the first sample exists.
 */
export const KNOWN_METRIC_KEYS: readonly string[] = [
  'datastore.latency.read_ms',
  'datastore.latency.write_ms',
  'datastore.space.used_bytes',
  'datastore.space.used_pct',
  'host.cpu.usage_pct',
  'host.disk.read_kbps',
  'host.disk.usage_kbps',
  'host.disk.write_kbps',
  'host.mem.usage_pct',
  'host.net.bytes_rx_kbps',
  'host.net.bytes_tx_kbps',
  'host.net.dropped_rx_total',
  'host.net.dropped_tx_total',
  'host.net.errors_rx_total',
  'host.net.errors_tx_total',
  'host.net.usage_kbps',
]

export type MetricCatalogDefinition = {
  collector_id: string
  key: string
  display_name: string
  unit: string
  entity_type: string
  series_mode: 'entity' | 'single'
  category: string
  description: string
}

let runtimeCatalog = new Map<string, MetricCatalogDefinition>()

export function installMetricCatalog(definitions: readonly MetricCatalogDefinition[]): void {
  runtimeCatalog = new Map(definitions.map((definition) => [definition.key, definition]))
}

export function metricSeriesMode(metricKey: string): 'entity' | 'single' {
  const configured = runtimeCatalog.get(metricKey.trim())?.series_mode
  if (configured) return configured
  const key = metricKey.trim()
  return ['host.', 'datastore.', 'vm.'].some((prefix) => key.startsWith(prefix)) ? 'entity' : 'single'
}

/** グラフで最初に選ぶ指標。並びでこれより前に来るキーが増えても変えない（Issue #563）。 */
const DEFAULT_METRIC_KEY = 'datastore.space.used_bytes'

/** 一覧から、グラフで最初に選ぶ指標を決める。既定の指標が無ければ先頭、一覧が空なら空文字。 */
export function pickDefaultMetricKey(keys: readonly string[]): string {
  return keys.includes(DEFAULT_METRIC_KEY) ? DEFAULT_METRIC_KEY : (keys[0] ?? '')
}

/**
 * Returns sorted unique keys: catalog plus anything already stored for the vCenter.
 */
export function mergeMetricKeyOptions(apiKeys: readonly string[]): string[] {
  const set = new Set<string>([...KNOWN_METRIC_KEYS, ...runtimeCatalog.keys(), ...apiKeys])
  return [...set].sort((a, b) => a.localeCompare(b))
}
