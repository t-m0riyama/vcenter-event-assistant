import { describe, expect, it } from 'vitest'
import { AT, INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LIST, SNAPSHOT_ID } from '../../test/incidentFixtures'
import {
  incidentCreateResponseSchema, incidentCreateSchema, incidentDetailSchema, incidentEntryCreateSchema,
  incidentLinkResponseSchema, incidentListSchema, incidentPatchSchema, incidentSnapshotLinksRequestSchema,
  incidentTimedLinksRequestSchema, timedIncidentSourceSchema,
} from './incidents'

describe('インシデント API のスキーマ', () => {
  it('一覧・詳細・作成と ID ごとの結果を読む', () => {
    expect(incidentListSchema.parse(INCIDENT_LIST).items[0].snapshot_count).toBe(1)
    expect(incidentDetailSchema.parse(INCIDENT_DETAIL)).toEqual(INCIDENT_DETAIL)
    expect(incidentDetailSchema.safeParse({ ...INCIDENT_DETAIL, alerts: [{ ...INCIDENT_DETAIL.alerts[0], source_exists: undefined }] }).success).toBe(false)
    const events = [{ id: 123, result: 'added', link_id: 1 }, { id: 124, result: 'not_found' }]
    expect(incidentLinkResponseSchema.parse({ results: events, added: 1 }).results).toEqual(events)
    const snapshots = [{ id: SNAPSHOT_ID, result: 'no_result' }]
    expect(incidentCreateResponseSchema.parse({
      incident: INCIDENT_DETAIL, link_results: { events, alerts: [], snapshots },
    }).link_results.snapshots).toEqual(snapshots)
  })

  it('ログの紐付けの項目が無い古い応答を既定値で読み、紐付けたログを読む', () => {
    const without = (value: object, key: string) => Object.fromEntries(Object.entries(value).filter(([name]) => name !== key))
    const legacyDetail = without(INCIDENT_DETAIL, 'logs')
    const legacyItem = without(INCIDENT_LIST.items[0], 'log_count')
    expect('logs' in legacyDetail).toBe(false)
    expect(incidentDetailSchema.parse(legacyDetail).logs).toEqual([])
    expect(incidentListSchema.parse({ items: [legacyItem], total: 1 }).items[0].log_count).toBe(0)
    expect(incidentCreateResponseSchema.parse({
      incident: legacyDetail, link_results: { events: [], alerts: [], snapshots: [] },
    }).link_results.logs).toEqual([])
    const log = {
      id: 1, incident_id: INCIDENT_ID, log_id: 55, vcenter_id: INCIDENT_ID, vcenter_name: 'demo-vc',
      collector_id: 'vcenter_ssh_logs', source_id: 'esx-1', log_kind: 'vmkernel', file_generation: 'gen-1',
      byte_offset: 0, host: 'demo-esxi', severity: 'error', occurred_at: null, collected_at: AT, effective_at: AT,
      message: '本文', message_truncated: false, added_by: '担当者', added_at: AT, source_exists: false,
    }
    expect(incidentDetailSchema.parse({ ...INCIDENT_DETAIL, logs: [log] }).logs).toEqual([log])
    expect(incidentCreateSchema.safeParse({ title: 'ログ', logs: [{ id: 55, occurred_at: AT }] }).success).toBe(true)
  })

  it('LLM の文を写した経過（kind が llm）を読み、知らない種類は断る', () => {
    const entry = { ...INCIDENT_DETAIL.entries[0], id: 9, kind: 'llm' }
    expect(incidentDetailSchema.parse({ ...INCIDENT_DETAIL, entries: [entry] }).entries).toEqual([entry])
    expect(incidentDetailSchema.safeParse({ ...INCIDENT_DETAIL, entries: [{ ...entry, kind: 'x' }] }).success).toBe(false)
  })

  it('時刻を変換せず、時刻か範囲の両端を要求する', () => {
    expect(timedIncidentSourceSchema.parse({ id: 1, occurred_at: AT }).occurred_at).toBe(AT)
    expect(timedIncidentSourceSchema.safeParse({ id: 1, occurred_from: AT, occurred_to: AT }).success).toBe(true)
    expect(timedIncidentSourceSchema.safeParse({ id: 1, occurred_to: AT }).success).toBe(false)
    expect(incidentTimedLinksRequestSchema.safeParse({ items: Array(101).fill({ id: 1, occurred_at: AT }) }).success).toBe(false)
    expect(incidentSnapshotLinksRequestSchema.safeParse({ snapshot_ids: ['bad-id'] }).success).toBe(false)
  })

  it('PATCH の省略と null、件名とメモの制約を扱う', () => {
    expect(incidentPatchSchema.parse({ revision: INCIDENT_ID, assignee: null })).toEqual({ revision: INCIDENT_ID, assignee: null })
    expect(incidentPatchSchema.safeParse({ revision: INCIDENT_ID, status: null }).success).toBe(false)
    expect(incidentPatchSchema.safeParse({ revision: INCIDENT_ID, title: null }).success).toBe(false)
    expect(incidentCreateSchema.safeParse({ title: '  ' }).success).toBe(false)
    expect(incidentEntryCreateSchema.safeParse({ body: 'あ'.repeat(4001) }).success).toBe(false)
  })
})
