import type { IncidentLlmGenerated, IncidentLlmPreview } from '../api/schemas/incidentLlmTexts'
import { INCIDENT_ID } from './incidentFixtures'

/** 元の名前の目印。対応表の欄にだけ出て、送る内容の欄には出ない。 */
export const ORIGINAL_HOST = 'esx-original-01.example.test'
export const HOST_TOKEN = '__LM_HOST_001__'
export const VCENTER_ID = '33333333-3333-4333-8333-333333333333'
export const DROPPED_VCENTER_ID = '44444444-4444-4444-8444-444444444444'

export const PREVIEW: IncidentLlmPreview = {
  preview_id: '55555555-5555-4555-8555-555555555555',
  kind: 'investigation_summary',
  target_scope: 'all',
  payload: { timelines: [{ rows: [{ id: 'E1', entity: HOST_TOKEN, event_type: 'vim.event.HostConnectionLostEvent' }] }] },
  token_map: [{ token: HOST_TOKEN, original: ORIGINAL_HOST }],
  not_sent_fields: { N: ['title', 'summary'] },
  input_sha256: 'a'.repeat(64),
  period_from: '2026-03-22T00:00:00Z',
  period_to: '2026-03-22T01:00:00Z',
  period_clipped_from: null,
  vcenters: [VCENTER_ID],
  vcenters_dropped: [],
  targets: [],
  targets_dropped: [],
  unidentified_copies: 0,
  omitted_sections: [],
  unreadable_saved_results: 0,
  excluded_alert_evidence_results: 0,
  copies_only: false,
  estimated_input_tokens: 1234,
  max_input_tokens: 8000,
  token_trimmed: { timelines: 0, saved_results: 0 },
  server_time: '2026-03-22T01:00:00Z',
  expires_at: '2026-03-22T01:15:00Z',
}

/** 生成の応答。戻した名前（元の名前）を含む文と、時刻のある根拠・無い根拠。 */
export const GENERATED: IncidentLlmGenerated = {
  id: 7,
  incident_id: INCIDENT_ID,
  kind: 'investigation_summary',
  target_scope: 'all',
  period_from: PREVIEW.period_from,
  period_to: PREVIEW.period_to,
  generated_by: 'alice',
  generated_at: '2026-03-22T01:05:00Z',
  input_sha256: PREVIEW.input_sha256,
  body: {
    period_summary: [{ text: `${ORIGINAL_HOST} の接続が切れました。`, refs: ['E1'], truncated: false }],
    suspects: [{ text: '管理ネットワークの断を疑います。', refs: ['E1', 'S1'], truncated: true }],
    next_checks: [],
  },
  evidence: [
    {
      id: 'E1', ref: { kind: 'incident_event', id: 11 }, label: '2026-03-22 00:10 UTC イベント vim.event.HostConnectionLostEvent',
      occurred_at_utc: '2026-03-22T00:10:00+00:00',
    },
    { id: 'S1', ref: { kind: 'incident_snapshot', id: 3 }, label: '保存した結果', occurred_at_utc: null },
  ],
  provider: 'openai',
  model: 'gpt-test',
  estimated_input_tokens: 1234,
  output_chars: 40,
  dropped_sentences: 2,
}
