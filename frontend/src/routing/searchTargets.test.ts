/** @vitest-environment happy-dom */
import { afterEach, describe, expect, it } from 'vitest'

import { parseAppHash } from './appHashRouting'
import { readCorrelationRange, readEventTypeLink } from './correlationRange'
import { entityFromHash } from './entityHash'
import { incidentIdFromHash } from './incidentHash'
import { searchTargetHash } from './searchTargets'
import { parseTimelineHash } from './timelineHash'

const VC = '11111111-1111-4111-8111-111111111111'

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

describe('横断検索の行き先（Issue #552）', () => {
  it('対象はその対象で絞った直近 24 時間のタイムライン（名前と moid を渡す）', () => {
    const hash = searchTargetHash({ kind: 'entity', vcenterId: VC, moid: 'vm-42', name: 'db 01/a' })
    expect(parseAppHash(hash).tab).toBe('timeline')
    const parsed = parseTimelineHash(hash)
    expect(parsed?.issue).toBeNull()
    expect(parsed?.conditions).toMatchObject({
      range: { mode: 'rolling', durationMs: 24 * 3_600_000 },
      anchor: null,
      vcenterId: VC,
      entity: 'db 01/a',
      entityMoid: 'vm-42',
    })
  })

  it('対象の詳細は #/entity/<vcenter_id>/<moid>（期間は付けず既定の 24h）', () => {
    const hash = searchTargetHash({ kind: 'entity-detail', vcenterId: VC, moid: 'datastore-1/x' })
    expect(parseAppHash(hash).tab).toBe('entity')
    expect(entityFromHash(hash)).toEqual({ ok: true, vcenterId: VC, moid: 'datastore-1/x', range: '24h', rangeIssue: null })
  })

  it('イベント種別は、その種別・すべての vCenter・最小スコア 0 のイベント一覧', () => {
    const hash = searchTargetHash({ kind: 'event-type', eventType: 'esx.problem.vmfs_heartbeat & 100%' })
    expect(parseAppHash(hash).tab).toBe('events')
    window.history.replaceState(null, '', hash)
    expect(readEventTypeLink()).toEqual({ eventType: 'esx.problem.vmfs_heartbeat & 100%', minScore: '0' })
    // 期間と vCenter の相関リンクとしては読まない（既存のリンクの読み方は変えない）
    expect(readCorrelationRange('events')).toBeNull()
  })

  it('インシデントは詳細', () => {
    const id = '33333333-3333-4333-8333-333333333333'
    const hash = searchTargetHash({ kind: 'incident', id })
    expect(parseAppHash(hash).tab).toBe('incidents')
    expect(incidentIdFromHash(hash)).toBe(id)
  })
})

describe('readEventTypeLink', () => {
  it('種別の無い URL・相関リンク・ほかのタブでは読まない', () => {
    for (const hash of [
      '#/events',
      '#/events?min_score=0',
      '#/events?event_type=',
      `#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z&event_type=X`,
      '#/logs?event_type=X',
      '#/events/x?event_type=X',
    ]) {
      window.history.replaceState(null, '', hash)
      expect(readEventTypeLink(), hash).toBeNull()
    }
  })

  it('最小スコアは数字のときだけ読む', () => {
    window.history.replaceState(null, '', '#/events?event_type=X&min_score=abc')
    expect(readEventTypeLink()).toEqual({ eventType: 'X' })
  })
})
