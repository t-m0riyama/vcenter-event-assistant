import { incidentTimelineAlarmCluesSchema } from '../api/schemas/incidentTimelineAlarmClues'

export const ALARM_ID = '22222222-2222-4222-8222-222222222222'
export const OTHER_ALARM_ID = '33333333-3333-4333-8333-333333333333'
export const ALARM_VCENTER = '44444444-4444-4444-8444-444444444444'

export const ALARM_CLUES = incidentTimelineAlarmCluesSchema.parse({
  alarm_interval_id: ALARM_ID,
  vcenter_id: ALARM_VCENTER,
  alarm_name: 'VM CPU usage',
  entity_moid: 'vm-clue',
  entity_name: 'alarm-vm',
  entity_type: 'VirtualMachine',
  from_utc: '2026-03-21T23:10:00Z',
  to_utc: '2026-03-22T00:40:00Z',
  anchor_utc: '2026-03-22T00:10:00Z',
  first_signal: {
    id: 'event:91',
    kind: 'event',
    timestamp_utc: '2026-03-21T23:45:00Z',
    level: 'error',
    title: 'VmGuestShutdownEvent',
    count: 1,
  },
  new_event_types: [{
    event_type: 'VmGuestShutdownEvent',
    count: 1,
    max_score: 75,
    first_seen_utc: '2026-03-21T23:45:00Z',
  }],
})

export function alarmInterval(id = ALARM_ID, overrides = {}) {
  return {
    id,
    vcenter_id: ALARM_VCENTER,
    vcenter_name: 'vc-alarm',
    alarm_key: `key-${id}`,
    alarm_name: ALARM_CLUES.alarm_name,
    alarm_moid: 'alarm-1',
    entity_name: ALARM_CLUES.entity_name,
    entity_moid: ALARM_CLUES.entity_moid,
    entity_type: ALARM_CLUES.entity_type,
    triggered_at: ALARM_CLUES.anchor_utc,
    last_triggered_at: ALARM_CLUES.anchor_utc,
    first_seen_at: '2026-03-22T00:10:30Z',
    last_seen_at: '2026-03-22T00:20:00Z',
    ended_at: '2026-03-22T00:21:00Z',
    end_reason: 'cleared',
    gap_count: 0,
    max_severity: 'red',
    last_severity: 'red',
    acknowledged: false,
    state: 'cleared',
    ...overrides,
  }
}
