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
})
export type MetricBaselineResponse = z.infer<typeof metricBaselineResponseSchema>
