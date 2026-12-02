import { describe, expect, it } from 'vitest'

import { metricBaselineResponseSchema } from './metrics'

describe('metricBaselineResponseSchema', () => {
  it('帯の応答を読める', () => {
    const parsed = metricBaselineResponseSchema.parse({
      enabled: true,
      weeks: 4,
      points: [{ hour_start: '2026-03-22T00:00:00Z', low: 1, median: 2.5, high: 4, weeks: 3 }],
    })
    expect(parsed.points[0].median).toBe(2.5)
  })

  it('無効のときは空の points を読める', () => {
    expect(metricBaselineResponseSchema.parse({ enabled: false, weeks: 4, points: [] }).points).toEqual([])
  })
})
