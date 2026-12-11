import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NetworkError } from '../api'
import { INCIDENT_ID } from '../test/incidentFixtures'
import { PREVIEW } from '../test/incidentLlmFixtures'
import { NETWORK_ERROR_MESSAGE } from '../utils/errors'
import { incidentLlmPreviewErrorMessage, incidentLlmSummaryUsable, previewIncidentLlmText } from './incidentLlmTexts'
import { appConfigSchema } from './schemas'

const api = vi.hoisted(() => ({ apiQuery: vi.fn() }))

vi.mock('../api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api')>(),
  apiQuery: api.apiQuery,
}))

describe('previewIncidentLlmText', () => {
  beforeEach(() => vi.clearAllMocks())

  it('何も変えない問い合わせ（apiQuery）で送り、応答を検査して返す', async () => {
    api.apiQuery.mockResolvedValue(PREVIEW)
    const signal = new AbortController().signal
    await expect(previewIncidentLlmText(INCIDENT_ID, { kind: 'report_draft', target_scope: 'linked' }, signal))
      .resolves.toEqual(PREVIEW)
    expect(api.apiQuery).toHaveBeenCalledExactlyOnceWith(
      `/api/incidents/${INCIDENT_ID}/llm-texts/preview`, { kind: 'report_draft', target_scope: 'linked' }, { signal },
    )
  })

  it('形の合わない応答は失敗にする', async () => {
    api.apiQuery.mockResolvedValue({ ...PREVIEW, input_sha256: 'not-a-hash' })
    await expect(previewIncidentLlmText(INCIDENT_ID, { kind: 'report_draft', target_scope: 'all' })).rejects.toThrow()
  })
})

describe('incidentLlmPreviewErrorMessage', () => {
  const error = (status: number, code: string | null, detail: unknown = null, retryAfter: number | null = null) =>
    new ApiError('サーバーの文', status, code, retryAfter, detail)

  it.each([
    [error(409, 'llm_anonymization_disabled'), '匿名化が無効のため'],
    [error(409, 'incident_llm_period_unknown'), 'インシデントの期間を決められません'],
    [error(409, 'incident_llm_no_targets'), '紐付いた対象がありません'],
    [error(404, null, 'Incident not found'), 'インシデントが見つかりません'],
    [error(404, null, 'Not Found'), 'LLM の要約は無効になっています'],
    [error(503, null, 'LLM が未設定です。'), 'LLM が設定されていない'],
    [error(503, null, 'busy'), 'タイムラインの読み込みと同じ枠を使うので、読み込みが終わってから'],
    [error(429, null, null, 30), '30 秒ほど待ってから'],
    [error(429, null, null, null), 'タイムラインの読み込みや調査資料の出力と同じ回数の枠'],
  ])('符号と状態ごとに決まった文にする（%#）', (err, expected) => {
    expect(incidentLlmPreviewErrorMessage(err)).toContain(expected)
  })

  it('通信の切断は問い合わせの文言のまま（反映を心配させない）', () => {
    expect(incidentLlmPreviewErrorMessage(new NetworkError(new TypeError('Failed to fetch'), false))).toBe(NETWORK_ERROR_MESSAGE)
  })
})

describe('incidentLlmSummaryUsable', () => {
  const base = { event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }

  it('使えるのは operator 以上で、設定の incident_llm_summary_available が真のときだけ', () => {
    const on = appConfigSchema.parse({ ...base, incident_llm_summary_enabled: true, incident_llm_summary_available: true })
    expect(incidentLlmSummaryUsable(on, true)).toBe(true)
    expect(incidentLlmSummaryUsable(on, false)).toBe(false)
    const unavailable = appConfigSchema.parse({ ...base, incident_llm_summary_enabled: true, incident_llm_summary_available: false })
    expect(incidentLlmSummaryUsable(unavailable, true)).toBe(false)
  })

  it('キーの無い古いサーバーの応答と、設定を読めないときは使えないとする', () => {
    expect(incidentLlmSummaryUsable(appConfigSchema.parse(base), true)).toBe(false)
    expect(incidentLlmSummaryUsable(null, true)).toBe(false)
  })
})
