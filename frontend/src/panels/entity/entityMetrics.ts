import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import type { MetricChartRowHost } from '../../metrics/buildMetricsChartModel'
import { metricName, metricUnit } from '../../metrics/metricLabels'
import type { MetricSeriesResponse } from '../../metrics/normalizeMetricSeriesResponse'
import type { EntityKind } from '../../routing/entityHash'

/*
 * 詳細画面の「主なメトリクス」の区画（``EntityMetricSection``）の既定の指標と、読み方の決まり（計画書 6.4）。
 * 部品のファイルを部品だけにする（Fast refresh）ため、ここに分ける。
 */

/** 区画が出す種類（計画書 4.0。クラスタとネットワークには指標が無いので、区画ごと出さない）。 */
export type MetricKind = Extract<EntityKind, 'host' | 'vm' | 'datastore'>

export type MetricDefault = {
  readonly key: string
  /** グラフの名前（単位を含む）。図の名前にも使う。``metricLabels`` の名前と単位から作る。 */
  readonly title: string
  /** 再試行のボタンの名前に使う、単位を含まない名前（``metricLabels`` の名前）。 */
  readonly name: string
  /** 単位（``metricLabels`` の単位）。 */
  readonly unit: string
  /** 平常の帯を読むか（決定 14。VM とデータストアは集計の対象に足さないので読まない）。 */
  readonly band: boolean
  /** 値が無い期間の文（計画書 6.4）。 */
  readonly empty: string
  /** グラフの下に出す説明。 */
  readonly note?: string
}

const NO_DATA = 'この期間は記録がありません。'
// 画面はコレクタの設定を知らない。VM の値が無い理由は設定と VM の状態で変わるので、言い切らない（Issue #563）。
// 上位の VM だけの記録（既定）では、値が 0 の指標は行を残さない
const VM_NO_DATA = 'この期間は記録がありません（値が 0、記録の対象外、収集の失敗などが考えられます）。'
/**
 * データストアの遅延の、値が無い期間の文（Issue #563）。無い理由（対応が取れない・記録を止めている・ホストを読めなかったなど）は
 * 画面からは分からないので、1 つに決めず、「遅延が無い」と読ませない。記録できない場合の一覧は利用者ガイド（entity-detail.md）に書く。
 */
const DATASTORE_LATENCY_NO_DATA = 'この期間は記録がありません（遅延が無いとは限りません。環境や設定によっては記録できません）。'
const DATASTORE_LATENCY_NOTE = '1 回の収集で読んだ時間（既定 5 分）の中の、このデータストアを使う全ホストの最大値です。平均ではありません。'

/** 名前と単位は ``metricLabels`` の正本から引く（グラフのタブ・タイムラインと同じ名前にする。区画で手書きしない）。 */
function labelled(key: string, rest: Omit<MetricDefault, 'key' | 'title' | 'name' | 'unit'>): MetricDefault {
  const name = metricName(key) ?? key
  const unit = metricUnit(key) ?? ''
  return { key, name, unit, title: unit ? `${name}（${unit}）` : name, ...rest }
}

/** 種類ごとの既定の指標（計画書 6.4、決定 13・14）。 */
export const ENTITY_METRIC_DEFAULTS: Readonly<Record<MetricKind, readonly MetricDefault[]>> = {
  host: [
    labelled('host.cpu.usage_pct', { band: true, empty: NO_DATA }),
    labelled('host.mem.usage_pct', { band: true, empty: NO_DATA }),
    labelled('host.cpu.ready_pct', { band: true, empty: 'この期間は記録がありません（電源の入った VM が無いホストでは記録しません）。' }),
    labelled('host.disk.max_latency_ms', { band: true, empty: NO_DATA, note: '収集の窓の中の最大値です。平均ではありません。' }),
  ],
  vm: [
    labelled('vm.cpu.ready_pct', { band: false, empty: VM_NO_DATA }),
    labelled('vm.mem.balloon_bytes', { band: false, empty: VM_NO_DATA }),
    labelled('vm.disk.latency_ms', { band: false, empty: VM_NO_DATA }),
  ],
  datastore: [
    labelled('datastore.space.used_pct', { band: false, empty: NO_DATA }),
    labelled('datastore.latency.read_ms', { band: false, empty: DATASTORE_LATENCY_NO_DATA, note: DATASTORE_LATENCY_NOTE }),
    labelled('datastore.latency.write_ms', { band: false, empty: DATASTORE_LATENCY_NO_DATA, note: DATASTORE_LATENCY_NOTE }),
  ],
}

/** カタログの ``entity_type``（vSphere の型の名前）。 */
export const CATALOG_ENTITY_TYPES: Readonly<Record<MetricKind, string>> = {
  host: 'HostSystem',
  vm: 'VirtualMachine',
  datastore: 'Datastore',
}

/** 設定（``vm_metrics_enabled``）で常時記録する環境でも誤りにならないよう、「既定では」と書く（Issue #563）。 */
export const VM_METRICS_NOTE = 'VM の値は、既定では、負荷の高いホストの上位の VM だけを記録します。VM の CPU・メモリの使用率は収集していません。'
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
 * 集計の対象外で、帯の点も無いと分かった問い合わせ（帯の応答の ``aggregated: false`` で ``points`` が空）。2 回目からは帯を
 * 読まない（計画書 6.4）。対象から外す前の帯が残っている問い合わせは覚えず、毎回読んで出す（読み直しで帯が消えないように）。
 *
 * 鍵は {@link notAggregatedKey}（vCenter・moid・指標・期間の種類）。外す前の帯が残っているかは対象と期間で違うので、
 * 指標のキーだけで覚えると、別のホストや長い期間で残っている帯まで読まなくなる（PR #637 のレビューで直した）。
 * パネルが同じ期間の種類のまま期間を進めた読み直しでは省ける。設定を変えたら、画面を読み直すまで覚えたまま。
 */
export const rememberedNotAggregated = new Set<string>()

/** {@link rememberedNotAggregated} の鍵。 */
export function notAggregatedKey(vcenterId: string, moid: string, metricKey: string, range: string): string {
  return JSON.stringify([vcenterId, moid, metricKey, range])
}

/** テスト用。覚えた「集計の対象外」を忘れる。 */
export function forgetRememberedBaselineKeys(): void {
  rememberedNotAggregated.clear()
}

/**
 * 値の行。間隔の 2.5 倍より開いたところに値の無い行を置き、線を切る（値が無いことを 0 や直線で描かない）。
 */
/**
 * 指標の線に渡す行（系列の点と、収集の間を切る ``v: null`` の行）。帯を重ねるために足した帯だけの行（``v`` が無い）は
 * 除く。線は ``connectNulls={false}`` なので、帯だけの行が点の間に挟まると、収集が続いていても線が切れるため
 * （PR #637 のレビューで直した。グラフのタブも、VM の線は系列ごとの行を ``data`` に渡している）。
 */
export function metricLineRows(rows: readonly MetricChartRowHost[]): MetricChartRowHost[] {
  return rows.filter((r) => r.v !== undefined)
}

export function seriesRows(series: MetricSeriesResponse, intervalSeconds: number): MetricChartRowHost[] {
  const gapMs = intervalSeconds * 1000 * 2.5
  const points = series.points
    .map((p) => ({ tMs: parseApiUtcInstantMs(p.sampled_at), v: p.value }))
    .filter((p) => Number.isFinite(p.tMs))
    .sort((a, b) => a.tMs - b.tMs)
  const rows: MetricChartRowHost[] = []
  points.forEach((p, i) => {
    const prev = points[i - 1]
    if (prev && p.tMs - prev.tMs > gapMs) rows.push({ tMs: prev.tMs + intervalSeconds * 1000, evCount: null, v: null })
    rows.push({ tMs: p.tMs, evCount: null, v: p.v })
  })
  return rows
}
