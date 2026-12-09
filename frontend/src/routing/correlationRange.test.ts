/** @vitest-environment happy-dom */
import { describe, expect, it } from 'vitest'
import { correlationHash, logsAroundEvent, readCorrelationRange } from './correlationRange'
import { parseAppHash } from './appHashRouting'

 describe('event/log correlation', () => {
  it('keeps the vCenter and exact UTC five-minute range in a shareable link', () => {
    const hash = logsAroundEvent('vc-1', '2026-10-02T10:00:25Z')
    window.history.replaceState(null, '', hash)
    expect(parseAppHash(hash).tab).toBe('logs')
    const range = readCorrelationRange('logs')
    expect(range).toEqual({ vcenterId: 'vc-1', from: '2026-10-02T09:55:25.000Z', to: '2026-10-02T10:05:25.000Z' })
    window.history.replaceState(null, '', correlationHash('events', range!))
    expect(parseAppHash(window.location.hash).tab).toBe('events')
    expect(readCorrelationRange('events')).toEqual(range)
  })
  it('ignores patternKey in event correlation links', () => {
    const range = { vcenterId: 'vc-1', from: '2026-10-02T10:00:00Z', to: '2026-10-02T10:05:00Z' }
    expect(correlationHash('events', { ...range, patternKey: 'v1:retry' })).toBe(correlationHash('events', range))
  })

  it('carries the event type only in event links', () => {
    const range = { vcenterId: 'vc-1', from: '2026-10-02T10:00:00Z', to: '2026-10-02T11:00:00Z', eventType: 'vim.event.X' }
    const hash = correlationHash('events', range)
    expect(new URLSearchParams(hash.split('?')[1]).get('event_type')).toBe('vim.event.X')
    window.history.replaceState(null, '', hash)
    expect(readCorrelationRange('events')).toEqual(range)
    expect(correlationHash('logs', range)).not.toContain('event_type')
    window.history.replaceState(null, '', hash.replace('#/events', '#/logs'))
    expect(readCorrelationRange('logs')).not.toHaveProperty('eventType')
  })

  it('carries the minimum score in event links and ignores non-numeric values', () => {
    const range = { vcenterId: 'vc-1', from: '2026-10-02T10:00:00Z', to: '2026-10-02T11:00:00Z', eventType: 'vim.event.X', minScore: '0' }
    const hash = correlationHash('events', range)
    window.history.replaceState(null, '', hash)
    expect(readCorrelationRange('events')).toEqual(range)
    window.history.replaceState(null, '', hash.replace('min_score=0', 'min_score=abc'))
    expect(readCorrelationRange('events')).not.toHaveProperty('minScore')
  })

  it('carries the target moid only in event links (Issue #553)', () => {
    const range = { vcenterId: 'vc-1', from: '2026-10-02T10:00:00Z', to: '2026-10-02T11:00:00Z', minScore: '1', entityMoid: 'host-10' }
    const hash = correlationHash('events', range)
    expect(new URLSearchParams(hash.split('?')[1]).get('entity_moid')).toBe('host-10')
    window.history.replaceState(null, '', hash)
    expect(readCorrelationRange('events')).toEqual(range)
    expect(correlationHash('logs', range)).not.toContain('entity_moid')
    window.history.replaceState(null, '', hash.replace('#/events', '#/logs'))
    expect(readCorrelationRange('logs')).not.toHaveProperty('entityMoid')
    window.history.replaceState(null, '', hash.replace('entity_moid=host-10', `entity_moid=${'x'.repeat(257)}`))
    expect(readCorrelationRange('events')).not.toHaveProperty('entityMoid')
  })

  it('rejects invalid or reversed ranges', () => {
    window.history.replaceState(null, '', '#/logs?vcenter_id=vc-1&from=bad&to=bad')
    expect(readCorrelationRange('logs')).toBeNull()
  })
})
