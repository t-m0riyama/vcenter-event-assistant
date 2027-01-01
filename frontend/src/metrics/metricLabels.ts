/**
 * メトリクスキーの日本語の名前と区切り（Issue #551）。
 *
 * 名前は利用者ガイド（graph.md・timeline.md・plugins.md）の用語に合わせる。タイムラインの
 * 「負荷の高い VM」も {@link metricName} を見出しに使うので、名前を変えるとその表示も変わる。
 * キー（URL・保存している設定・API に渡す値）は変えない。表に無いキー（プラグインが追加したもの
 * など）は内部の名前のまま「その他」に入れる。
 */

export type MetricGroupLabel = 'ホスト' | 'VM' | 'データストア' | 'その他'

type MetricLabel = { group: Exclude<MetricGroupLabel, 'その他'>; name: string; unit: string }

/** 区切りごとに、選択肢に出す順で並べる。 */
const METRIC_LABELS: ReadonlyArray<readonly [string, MetricLabel]> = [
  ['host.cpu.usage_pct', { group: 'ホスト', name: 'CPU 使用率', unit: '%' }],
  ['host.cpu.ready_pct', { group: 'ホスト', name: 'CPU Ready', unit: '%' }],
  ['host.mem.usage_pct', { group: 'ホスト', name: 'メモリ使用率', unit: '%' }],
  ['host.mem.state', { group: 'ホスト', name: 'メモリ状態', unit: '0〜4' }],
  ['host.disk.max_latency_ms', { group: 'ホスト', name: 'ディスク遅延', unit: 'ms' }],
  ['host.disk.usage_kbps', { group: 'ホスト', name: 'ディスク I/O の合計', unit: 'KB/s' }],
  ['host.disk.read_kbps', { group: 'ホスト', name: 'ディスクの読み取り', unit: 'KB/s' }],
  ['host.disk.write_kbps', { group: 'ホスト', name: 'ディスクの書き込み', unit: 'KB/s' }],
  ['host.net.usage_kbps', { group: 'ホスト', name: 'ネットワークの使用量', unit: 'KB/s' }],
  ['host.net.bytes_rx_kbps', { group: 'ホスト', name: 'ネットワークの受信', unit: 'KB/s' }],
  ['host.net.bytes_tx_kbps', { group: 'ホスト', name: 'ネットワークの送信', unit: 'KB/s' }],
  ['host.net.errors_rx_total', { group: 'ホスト', name: '受信エラー', unit: 'パケット' }],
  ['host.net.errors_tx_total', { group: 'ホスト', name: '送信エラー', unit: 'パケット' }],
  ['host.net.dropped_rx_total', { group: 'ホスト', name: '受信ドロップ', unit: 'パケット' }],
  ['host.net.dropped_tx_total', { group: 'ホスト', name: '送信ドロップ', unit: 'パケット' }],
  ['vm.cpu.ready_pct', { group: 'VM', name: 'CPU Ready', unit: '%' }],
  ['vm.cpu.costop_pct', { group: 'VM', name: 'Co-Stop', unit: '%' }],
  ['vm.mem.balloon_bytes', { group: 'VM', name: 'バルーン', unit: 'バイト' }],
  ['vm.mem.swapped_bytes', { group: 'VM', name: 'スワップ', unit: 'バイト' }],
  ['vm.disk.latency_ms', { group: 'VM', name: 'ディスク遅延', unit: 'ms' }],
  ['datastore.space.used_pct', { group: 'データストア', name: '容量の使用率', unit: '%' }],
  ['datastore.space.used_bytes', { group: 'データストア', name: '容量の使用量', unit: 'バイト' }],
  ['datastore.latency.read_ms', { group: 'データストア', name: '読み取りの遅延', unit: 'ms' }],
  ['datastore.latency.write_ms', { group: 'データストア', name: '書き込みの遅延', unit: 'ms' }],
]

const labelsByKey = new Map<string, MetricLabel>(METRIC_LABELS)
const orderByKey = new Map<string, number>(METRIC_LABELS.map(([key], index) => [key, index]))
const GROUP_ORDER: readonly MetricGroupLabel[] = ['ホスト', 'VM', 'データストア', 'その他']

/** 単位を含まない日本語の名前。対応が無ければ `undefined`。 */
export function metricName(metricKey: string): string | undefined {
  return labelsByKey.get(metricKey)?.name
}

/** 単位（例: 「%」「ms」）。対応が無ければ `undefined`。 */
export function metricUnit(metricKey: string): string | undefined {
  return labelsByKey.get(metricKey)?.unit
}

/** 選択肢の文言。例: 「CPU Ready（%）— host.cpu.ready_pct」。対応が無ければキーのまま。 */
export function metricOptionLabel(metricKey: string): string {
  const label = labelsByKey.get(metricKey)
  return label ? `${label.name}（${label.unit}）— ${metricKey}` : metricKey
}

/** キーを対象の種類で区切る。区切りの中は表の順、「その他」は受け取った順。空の区切りは返さない。 */
export function groupMetricKeys(metricKeys: readonly string[]): { label: MetricGroupLabel; keys: string[] }[] {
  const buckets = new Map<MetricGroupLabel, string[]>(GROUP_ORDER.map((group) => [group, []]))
  for (const key of new Set(metricKeys)) {
    buckets.get(labelsByKey.get(key)?.group ?? 'その他')!.push(key)
  }
  return GROUP_ORDER.flatMap((label) => {
    const keys = buckets.get(label)!
    if (label !== 'その他') keys.sort((a, b) => orderByKey.get(a)! - orderByKey.get(b)!)
    return keys.length > 0 ? [{ label, keys }] : []
  })
}
