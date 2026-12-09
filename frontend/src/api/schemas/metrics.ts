import { z } from 'zod'

/** `GET /api/metrics/baseline` の 1 時間帯の帯。`hour_start` は時間帯の始まり（UTC）。 */
export const metricBaselinePointSchema = z.object({
  hour_start: z.string(),
  low: z.number(),
  median: z.number(),
  high: z.number(),
  weeks: z.number().int(),
})
export type MetricBaselinePoint = z.infer<typeof metricBaselinePointSchema>

/** 帯を作れない時間帯（使える週が 2 つ未満）は `points` に入らない。 */
export const metricBaselineResponseSchema = z.object({
  enabled: z.boolean(),
  weeks: z.number().int(),
  points: z.array(metricBaselinePointSchema),
  /**
   * 指標が平常の帯の集計の対象（`BASELINE_METRIC_KEYS`）か。対象のときは API が項目を出さないので、無ければ真。
   * 対象外でも、外す前の集計が残っていれば `points` はある（グラフのタブはそのまま帯を描く）。
   */
  aggregated: z.boolean().default(true),
})
export type MetricBaselineResponse = z.infer<typeof metricBaselineResponseSchema>

/** `GET /api/metrics/catalog` の 1 つの指標（詳細画面が使う項目だけを読む）。 */
export const metricCatalogEntrySchema = z.object({
  key: z.string(),
  entity_type: z.string(),
})

export const metricCatalogResponseSchema = z.object({
  metrics: z.array(metricCatalogEntrySchema),
})
export type MetricCatalogResponse = z.infer<typeof metricCatalogResponseSchema>
