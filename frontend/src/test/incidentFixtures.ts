import type { IncidentDetail, IncidentList } from '../api/schemas/incidents'

export const INCIDENT_ID = '11111111-1111-4111-8111-111111111111'
export const SNAPSHOT_ID = '22222222-2222-4222-8222-222222222222'
export const AT = '2026-03-22T00:10:00.123456Z'
export const INCIDENT_TITLE = 'ホスト接続が断続的に切断'
export const INCIDENT_DETAIL: IncidentDetail = {
  id: INCIDENT_ID,
  title: INCIDENT_TITLE,
  status: 'monitoring',
  level: 'error',
  assignee: '担当者',
  started_at: AT,
  resolved_at: null,
  created_by: '担当者',
  updated_by: '担当者',
  created_at: AT,
  updated_at: AT,
  revision: '33333333-3333-4333-8333-333333333333',
  summary: '管理ネットワークを調査中',
  diagnostic_runs: [],
  entries: [
    { id: 1, incident_id: INCIDENT_ID, kind: 'note', body: '再発の有無を確認', author: '担当者', created_at: AT, deleted_by: null, deleted_at: null },
    { id: 2, incident_id: INCIDENT_ID, kind: 'note', body: '', author: '担当者', created_at: AT, deleted_by: '管理者', deleted_at: AT },
  ],
  events: [{
    id: 1, incident_id: INCIDENT_ID, event_id: 123, vcenter_id: INCIDENT_ID, vcenter_name: 'demo-vc',
    entity_moid: 'host-1', entity_name: 'demo-esxi', collector_id: 'events', vmware_key: 1234,
    occurred_at: AT, added_at: AT, added_by: '担当者', source_exists: true, event_type: 'HostConnectionLostEvent',
    severity: 'error', notable_score: 50, entity_type: 'HostSystem', user_name: null, message: '接続を失いました',
    user_comment: 'vCenter を確認',
  }],
  alerts: [{
    id: 1, incident_id: INCIDENT_ID, alert_history_id: 13, rule_id: 10, rule_name: '切断の通知', rule_type: 'event_pattern',
    alert_level: 'warning', state: 'firing', context_key: 'demo-esxi', vcenter_id: null, vcenter_name: null,
    entity_moid: null, entity_name: null, occurred_at: AT, added_at: AT, added_by: '担当者', source_exists: false,
  }],
  snapshots: [{
    id: 1, snapshot_id: SNAPSHOT_ID, operator_note: '切断時の保存結果', snapshot_kind: 'manual',
    from_time: '2026-03-22T00:00:00Z', to_time: '2026-03-22T01:00:00Z', created_at: AT, has_result: true,
  }],
  logs: [],
}
/** 紐付けたログの例（Issue #548）。1 件目は元の行が残り、2 件目は元の行が消えて本文を保存時に切り詰めた。 */
export const INCIDENT_LOG_LINKS: IncidentDetail['logs'] = [
  {
    id: 5, incident_id: INCIDENT_ID, log_id: 70, vcenter_id: INCIDENT_ID, vcenter_name: 'demo-vc',
    collector_id: 'vcenter_ssh_logs', source_id: 'esx-source-1', log_kind: 'vmkernel', file_generation: 'gen-1',
    byte_offset: 100, host: 'demo-esxi-01', severity: 'error', occurred_at: '2026-03-22T00:05:00Z',
    collected_at: '2026-03-22T00:05:02Z', effective_at: '2026-03-22T00:05:00Z',
    message: 'ストレージへの応答が遅れています', message_truncated: false, added_by: '担当者', added_at: AT, source_exists: true,
  },
  {
    id: 6, incident_id: INCIDENT_ID, log_id: 71, vcenter_id: INCIDENT_ID, vcenter_name: 'demo-vc',
    collector_id: 'vcenter_ssh_logs', source_id: 'esx-source-2', log_kind: 'hostd', file_generation: 'gen-1',
    byte_offset: 200, host: 'demo-esxi-02', severity: 'warning', occurred_at: null,
    collected_at: '2026-03-22T00:06:00Z', effective_at: '2026-03-22T00:06:00Z',
    message: `管理サービスが応答しません\n${'詳細な行 '.repeat(40)}`, message_truncated: true, added_by: '担当者', added_at: AT, source_exists: false,
  },
]
export const INCIDENT_LIST: IncidentList = {
  items: [{ ...INCIDENT_DETAIL, event_count: 1, alert_count: 1, snapshot_count: 1, log_count: 0 }],
  total: 1,
}
