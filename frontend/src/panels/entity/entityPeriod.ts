import type { EntityRangeKey } from '../../routing/entityHash'
import { TIMELINE_ROLLING_PRESETS } from '../../routing/timelineHash'

/**
 * 区画の期間（区画を作ったときの時刻から、直近の range）。UTC の ISO 8601。
 * 詳細画面は対象か期間が変わると区画を作り直すので、区画は作ったときに 1 回だけ呼ぶ。
 */
export function entityPeriodOf(range: EntityRangeKey, now: number = Date.now()): { from: string; to: string } {
  const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.key === range) ?? TIMELINE_ROLLING_PRESETS[2]
  return { from: new Date(now - preset.durationMs).toISOString(), to: new Date(now).toISOString() }
}
