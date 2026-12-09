import type { EntityKind } from '../../routing/entityHash'

/*
 * 詳細画面の「主なメトリクス」の区画（``EntityMetricSection``）の既定の指標と、読み方の決まり（計画書 6.4）。
 * 部品のファイルを部品だけにする（Fast refresh）ため、ここに分ける。
 */

/** 区画が出す種類（計画書 4.0。クラスタとネットワークには指標が無いので、区画ごと出さない）。 */
export type MetricKind = Extract<EntityKind, 'host' | 'vm' | 'datastore'>

export type MetricDefault = {
  readonly key: string
  /** グラフの名前（単位を含む）。図の名前にも使う。 */
  readonly title: string
  /** 再試行のボタンの名前に使う、単位を含まない名前。 */
  readonly name: string
  /** 平常の帯を読むか（決定 14。VM とデータストアは集計の対象に足さないので読まない）。 */
  readonly band: boolean
  /** 値が無い期間の文（計画書 6.4）。 */
  readonly empty: string
  /** グラフの下に出す説明。 */
  readonly note?: string
}

const NO_DATA = 'この期間は記録がありません。'

/** 種類ごとの既定の指標（計画書 6.4、決定 13・14）。 */
export const ENTITY_METRIC_DEFAULTS: Readonly<Record<MetricKind, readonly MetricDefault[]>> = {
  host: [
    { key: 'host.cpu.usage_pct', title: 'CPU 使用率（%）', name: 'CPU 使用率', band: true, empty: NO_DATA },
    { key: 'host.mem.usage_pct', title: 'メモリ使用率（%）', name: 'メモリ使用率', band: true, empty: NO_DATA },
    {
      key: 'host.cpu.ready_pct', title: 'CPU Ready（%）', name: 'CPU Ready', band: true,
      empty: 'この期間は記録がありません（電源の入った VM が無いホストでは記録しません）。',
    },
    {
      key: 'host.disk.max_latency_ms', title: 'ディスクの最大遅延（ms）', name: 'ディスクの最大遅延', band: true, empty: NO_DATA,
      note: '収集の窓の中の最大値です。平均ではありません。',
    },
  ],
  vm: [
    { key: 'vm.cpu.ready_pct', title: 'CPU Ready（%）', name: 'CPU Ready', band: false, empty: '' },
    { key: 'vm.mem.balloon_bytes', title: 'バルーン（バイト）', name: 'バルーン', band: false, empty: '' },
    { key: 'vm.disk.latency_ms', title: 'ディスク遅延（ms）', name: 'ディスク遅延', band: false, empty: '' },
  ].map((d) => ({ ...d, empty: 'この期間は記録がありません（負荷の高いホストの上位の VM だけを記録します）。' })),
  datastore: [
    { key: 'datastore.space.used_pct', title: '容量の使用率（%）', name: '容量の使用率', band: false, empty: NO_DATA },
  ],
}

/** カタログの ``entity_type``（vSphere の型の名前）。 */
export const CATALOG_ENTITY_TYPES: Readonly<Record<MetricKind, string>> = {
  host: 'HostSystem',
  vm: 'VirtualMachine',
  datastore: 'Datastore',
}

export const VM_METRICS_NOTE = 'VM の値は、負荷の高いホストの上位の VM だけを記録します。VM の CPU・メモリの使用率は収集していません。'
export const NO_METRICS_IN_CATALOG = 'この種類の主な指標は、収集の定義にありません。'

/** 性能の間隔が分からないとき（設定を読む前）に仮定する間隔。下限（60 秒）にして、点を取りこぼさない。 */
export const SHORTEST_SAMPLE_INTERVAL_SECONDS = 60
/** ``GET /api/metrics`` の ``limit`` の上限。 */
const MAX_LIMIT = 10_000

/**
 * 小さなグラフの ``limit``（計画書 6.4: 期間 ÷ 性能の間隔 + 余裕）。API は古い順に切るので、足りないと新しい点が欠ける。
 * 余裕は 1 割と 10 点（収集の遅れ・再収集で間隔より細かく入る点の分）。間隔が分からないときは下限の 60 秒とみなす。
 */
export function metricSeriesLimit(period: { from: string; to: string }, intervalSeconds: number | null | undefined): number {
  const interval = intervalSeconds && intervalSeconds > 0 ? intervalSeconds : SHORTEST_SAMPLE_INTERVAL_SECONDS
  const spanSeconds = Math.max(0, (Date.parse(period.to) - Date.parse(period.from)) / 1000)
  const expected = Math.ceil(spanSeconds / interval)
  return Math.min(MAX_LIMIT, Math.max(1, expected + Math.ceil(expected / 10) + 10))
}

/**
 * 集計の対象外と分かった指標（帯の応答の ``aggregated: false``）。2 回目からは帯を読まない（計画書 6.4）。
 * 対象は設定（``BASELINE_METRIC_KEYS``）で決まり、対象・vCenter によらないので、指標のキーだけで覚える。
 * 設定を変えたら、画面を読み直すまで覚えたまま。
 */
export const rememberedNotAggregated = new Set<string>()

/** テスト用。覚えた「集計の対象外」を忘れる。 */
export function forgetRememberedBaselineKeys(): void {
  rememberedNotAggregated.clear()
}

