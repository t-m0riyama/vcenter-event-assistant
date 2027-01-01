import { z } from 'zod'

import { apiGet } from '../../api'
import { groupMetricKeys, metricName } from '../../metrics/metricLabels'
import type { TimelineSourceKind, TimelineSymptomId } from '../../routing/timelineHash'

/**
 * 手掛かりが 0 件のときに添える、収集していないデータの注記（Issue #554）。
 * 既存の API（viewer 以上）の応答から分かることだけを書き、理由は推測しない。
 *
 * - `GET /api/plugins/collectors`: コレクタの有効・無効・読み込みの失敗と、vCenter ごとの直近の実行の成否。
 * - `GET /api/metrics/catalog`: 指標のキーを記録するコレクタ（読み込まれているコレクタの定義）。
 * - `GET /api/plugins/collectors/event-spans`: イベントを取りこぼさずに取った範囲（Issue #443）。範囲を記録する
 *   コレクタ（組み込みのイベントとタスク）だけが書き、途切れずに続く間は 1 行を延ばし、途切れたら新しい行を書く。
 *   そのため、期間に重なる行が同じ vCenter・コレクタで 2 つ以上あれば、期間の中で途切れている。
 *   行が無いことは途切れを意味しない（記録しないコレクタ・記録を始める前の期間がある）。
 */

const runSchema = z.object({ vcenter_id: z.string(), vcenter_name: z.string(), status: z.enum(['idle', 'running', 'ok', 'failed']) })
const collectorSchema = z.object({
  id: z.string(),
  display_name: z.string().nullable(),
  status: z.enum(['enabled', 'disabled', 'failed']),
  data_kinds: z.array(z.string()),
  runs: z.array(runSchema),
})
const collectorsSchema = z.object({ collectors: z.array(collectorSchema) })
const catalogSchema = z.object({ metrics: z.array(z.object({ key: z.string(), collector_id: z.string() })) })
const spansSchema = z.object({
  items: z.array(z.object({ collector_id: z.string(), vcenter_id: z.string(), vcenter_name: z.string() })),
  total: z.number(),
})

export type CollectionFacts = {
  readonly collectors: readonly z.infer<typeof collectorSchema>[]
  readonly catalog: readonly { readonly key: string; readonly collector_id: string }[]
  readonly spans: readonly z.infer<typeof spansSchema>['items'][number][]
  /** 期間に重なる範囲の行の数（`spans` は上限で切ったもの）。 */
  readonly spansTotal: number
}

/** 取りきった範囲を読む上限（API の上限）。 */
const SPAN_LIMIT = 200

export async function fetchCollectionFacts(
  period: { from: string; to: string; vcenterId: string | null },
  signal?: AbortSignal,
): Promise<CollectionFacts> {
  const params = new URLSearchParams({ from: period.from, to: period.to, limit: String(SPAN_LIMIT) })
  if (period.vcenterId) params.set('vcenter_id', period.vcenterId)
  const [collectors, catalog, spans] = await Promise.all([
    apiGet<unknown>('/api/plugins/collectors', signal).then((raw) => collectorsSchema.parse(raw)),
    apiGet<unknown>('/api/metrics/catalog', signal).then((raw) => catalogSchema.parse(raw)),
    apiGet<unknown>(`/api/plugins/collectors/event-spans?${params}`, signal).then((raw) => spansSchema.parse(raw)),
  ])
  return { collectors: collectors.collectors, catalog: catalog.metrics, spans: spans.items, spansTotal: spans.total }
}

const KIND_LABELS: Record<string, string> = { event: 'イベント', metric: 'メトリクス', log: 'ログ' }

function collectorLabel(collector: CollectionFacts['collectors'][number]): string {
  const kinds = collector.data_kinds.map((kind) => KIND_LABELS[kind] ?? kind).join('・')
  return `${collector.display_name ?? collector.id}${kinds ? `（${kinds}）` : ''}`
}

/** 英数字と日本語の間に空白を入れてつなぐ。 */
function joinSpaced(...parts: readonly string[]): string {
  return parts.reduce((left, right) => left + (/[\x21-\x7e]$/.test(left) || /^[\x21-\x7e]/.test(right) ? ' ' : '') + right)
}

/** 記録するコレクタが読み込まれていない指標の注記。「ディスク遅延」だけでは何の遅延か分からないので、対象の種類ごとに 1 行にする。 */
function missingCollectorNotes(metricKeys: readonly string[]): string[] {
  return groupMetricKeys(metricKeys).map(({ label, keys }) => {
    const names = keys.map((key) => metricName(key) ?? key).join('・')
    const subject = label === 'その他' ? names : joinSpaced(label, 'の', names)
    return joinSpaced(subject, 'を記録するコレクタは読み込まれていません。')
  })
}

export type CollectionScope = {
  /** 読み込んだ結果の種別。 */
  readonly sources: readonly TimelineSourceKind[]
  /** 症状で確かめるメトリクスのキー。 */
  readonly metricKeys: readonly string[]
  /** 読み込んだ結果の vCenter（すべてなら null）。 */
  readonly vcenterId: string | null
  /** 登録されている vCenter の数（分からなければ null）。 */
  readonly vcenterCount: number | null
  readonly symptomId: TimelineSymptomId
}

/** 収集の状態から分かる、手掛かりに入らなかったデータの注記。問題が見えなければ空。 */
export function collectionNotes(facts: CollectionFacts, scope: CollectionScope): string[] {
  if (scope.vcenterCount === 0) return ['vCenter が登録されていません。']
  const notes: string[] = []
  const byId = new Map(facts.collectors.map((collector) => [collector.id, collector]))
  const related = new Set<string>()
  if (scope.sources.includes('event')) {
    const eventCollectors = facts.collectors.filter((collector) => collector.data_kinds.includes('event'))
    if (eventCollectors.length === 0) notes.push('イベントを収集するコレクタがありません。')
    for (const collector of eventCollectors) related.add(collector.id)
  }
  const missing: string[] = []
  for (const key of scope.metricKeys) {
    const owner = facts.catalog.find((definition) => definition.key === key)?.collector_id
    if (owner) related.add(owner)
    else missing.push(key)
  }
  notes.push(...missingCollectorNotes(missing))
  for (const id of related) {
    const collector = byId.get(id)
    if (!collector) continue
    const label = collectorLabel(collector)
    if (collector.status === 'disabled') notes.push(`${label}の収集は無効です。`)
    else if (collector.status === 'failed') notes.push(`${label}は読み込みに失敗しています。`)
    for (const run of collector.runs) {
      if (run.status !== 'failed' || (scope.vcenterId && run.vcenter_id !== scope.vcenterId)) continue
      notes.push(`${label}の直近の収集が失敗しています（${run.vcenter_name}）。`)
    }
  }
  const spanCounts = new Map<string, { collectorId: string; vcenterName: string; count: number }>()
  for (const span of facts.spans) {
    if (scope.vcenterId && span.vcenter_id !== scope.vcenterId) continue
    const key = `${span.vcenter_id}\u0000${span.collector_id}`
    const entry = spanCounts.get(key) ?? { collectorId: span.collector_id, vcenterName: span.vcenter_name, count: 0 }
    spanCounts.set(key, { ...entry, count: entry.count + 1 })
  }
  for (const { collectorId, vcenterName, count } of spanCounts.values()) {
    if (count < 2) continue
    const collector = byId.get(collectorId)
    notes.push(`${collector ? collectorLabel(collector) : collectorId}の収集が、期間の中で途切れています（${vcenterName}）。`)
  }
  if (facts.spansTotal > facts.spans.length) notes.push('収集の記録が多いため、収集の途切れは一部の記録だけで確かめました。')
  // 事実として常に添える。画面は builtin.vcenter.host_top_vms の設定（vm_metrics_enabled）を知らないので、既定の範囲として書く
  if (scope.symptomId === 'vm-slow') notes.push('VM の指標は、既定では、負荷の高いホストの上位の VM だけを記録します。')
  return notes
}
