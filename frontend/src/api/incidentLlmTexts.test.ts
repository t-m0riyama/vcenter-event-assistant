import { ZodError } from 'zod'

import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NetworkError } from '../api'
import { INCIDENT_ID } from '../test/incidentFixtures'
import { GENERATED, PREVIEW } from '../test/incidentLlmFixtures'
import { NETWORK_ERROR_MESSAGE } from '../utils/errors'
import {
  generateIncidentLlmText, incidentLlmGenerateFailure, incidentLlmPreviewErrorMessage, incidentLlmSummarySettings,
  listIncidentLlmTexts, listIncidentLlmTextsAcross, previewIncidentLlmText,
} from './incidentLlmTexts'
import { appConfigSchema } from './schemas'

const api = vi.hoisted(() => ({ apiQuery: vi.fn(), apiPost: vi.fn(), apiGet: vi.fn() }))

vi.mock('../api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api')>(),
  apiQuery: api.apiQuery,
  apiPost: api.apiPost,
  apiGet: api.apiGet,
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

  it('サーバーの時刻（server_time）の無い応答は失敗にする（期限を端末の時計のずれを除いて数えるため）', async () => {
    api.apiQuery.mockResolvedValue({ ...PREVIEW, server_time: undefined })
    await expect(previewIncidentLlmText(INCIDENT_ID, { kind: 'report_draft', target_scope: 'all' })).rejects.toThrow()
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
    [error(404, null, 'Not Found'), 'LLM の要約は無効になっています。管理者に確かめてください'],
    [error(503, 'llm_not_configured'), 'LLM が設定されていない'],
    // 文の一致では見分けない（符号 llm_not_configured だけ。PR E2a-0）。
    [error(503, null, 'LLM が未設定です。'), 'タイムラインの読み込みと同じ枠'],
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

describe('incidentLlmSummarySettings', () => {
  const base = { event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }
  const on = { ...base, incident_llm_summary_enabled: true, incident_llm_summary_available: true, incident_llm_summary_timeout_seconds: 90 }

  it('使えるのは operator 以上で、設定の incident_llm_summary_available が真のときだけ。時間切れの秒数を返す', () => {
    expect(incidentLlmSummarySettings(appConfigSchema.parse(on), true)).toEqual({ timeoutSeconds: 90 })
    expect(incidentLlmSummarySettings(appConfigSchema.parse(on), false)).toBeNull()
    expect(incidentLlmSummarySettings(appConfigSchema.parse({ ...on, incident_llm_summary_available: false }), true)).toBeNull()
  })

  it('キーの無い古いサーバーの応答（時間切れを含む）と、設定を読めないときは使えないとする', () => {
    expect(incidentLlmSummarySettings(appConfigSchema.parse(base), true)).toBeNull()
    const noTimeout = { ...on, incident_llm_summary_timeout_seconds: undefined }
    expect(incidentLlmSummarySettings(appConfigSchema.parse(noTimeout), true)).toBeNull()
    expect(incidentLlmSummarySettings(null, true)).toBeNull()
  })
})

describe('generateIncidentLlmText と listIncidentLlmTexts', () => {
  beforeEach(() => vi.clearAllMocks())
  const body = { preview_id: PREVIEW.preview_id, input_sha256: PREVIEW.input_sha256 }

  it('生成は変更の要求（apiPost）で、プレビューの ID と指紋だけを送る（対応表は送らない）', async () => {
    api.apiPost.mockResolvedValue(GENERATED)
    const signal = new AbortController().signal
    await expect(generateIncidentLlmText(INCIDENT_ID, body, signal)).resolves.toEqual(GENERATED)
    expect(api.apiPost).toHaveBeenCalledExactlyOnceWith(`/api/incidents/${INCIDENT_ID}/llm-texts`, body, undefined, signal)
    expect(JSON.stringify(api.apiPost.mock.calls[0])).not.toContain(PREVIEW.token_map[0].original)
  })

  it('ほかの欄は送らない', async () => {
    await expect(generateIncidentLlmText(INCIDENT_ID, { ...body, token_map: [] } as typeof body)).rejects.toThrow()
    expect(api.apiPost).not.toHaveBeenCalled()
  })

  it('一覧は GET で読む', async () => {
    const summary = { ...GENERATED, body: undefined, evidence: undefined, dropped_sentences: undefined }
    api.apiGet.mockResolvedValue({ items: [summary] })
    const [item] = await listIncidentLlmTexts(INCIDENT_ID)
    expect(item).toMatchObject({ id: GENERATED.id, kind: GENERATED.kind, generated_by: 'alice', input_sha256: PREVIEW.input_sha256 })
    expect(api.apiGet).toHaveBeenCalledWith(`/api/incidents/${INCIDENT_ID}/llm-texts`, undefined)
  })
})

describe('listIncidentLlmTextsAcross', () => {
  beforeEach(() => vi.clearAllMocks())
  const item = { ...GENERATED, incident_title: '件名', incident_status: 'open' }

  it('カーソルを符号化して GET で読み、モデルの無い行を受け取る', async () => {
    api.apiGet.mockResolvedValue({ items: [{ ...item, provider: undefined, model: undefined }], next_cursor: 'n' })
    const signal = new AbortController().signal
    const page = await listIncidentLlmTextsAcross('a+/=', signal)
    expect(page).toMatchObject({ items: [{ id: GENERATED.id, incident_title: '件名', incident_status: 'open' }], next_cursor: 'n' })
    expect(api.apiGet).toHaveBeenCalledWith('/api/incident-llm-texts?cursor=a%2B%2F%3D', signal)
    await listIncidentLlmTextsAcross(null)
    expect(api.apiGet).toHaveBeenLastCalledWith('/api/incident-llm-texts', undefined)
  })

  it('経路の無い古いサーバー（404）は null。ほかの失敗と形の違いは投げる', async () => {
    api.apiGet.mockRejectedValueOnce(new ApiError('Not Found', 404, null, null, 'Not Found'))
    await expect(listIncidentLlmTextsAcross(null)).resolves.toBeNull()
    api.apiGet.mockRejectedValueOnce(new ApiError('x', 500, null, null, null))
    await expect(listIncidentLlmTextsAcross(null)).rejects.toThrow('x')
    api.apiGet.mockResolvedValueOnce({ items: [{ ...item, input_sha256: undefined }], next_cursor: null })
    await expect(listIncidentLlmTextsAcross(null)).rejects.toBeInstanceOf(ZodError)
  })
})

describe('incidentLlmGenerateFailure', () => {
  const error = (status: number, code: string | null, detail: unknown = null, retryAfter: number | null = null) =>
    new ApiError('サーバーの文', status, code, retryAfter, detail)

  it.each([
    // 一時保存を使った・使えない: プレビューを捨てて作り直させる。
    [error(409, 'preview_expired'), 'remake', 'プレビューの期限が切れたか、すでに使われています'],
    [error(409, 'incident_llm_input_too_large'), 'remake', '入力の上限を超えています'],
    [error(504, 'incident_llm_timeout'), 'remake', '時間内に返りませんでした。生成した文はありません'],
    [error(502, 'incident_llm_failed'), 'remake', 'LLM の呼び出しに失敗しました'],
    [error(502, 'incident_llm_invalid_output'), 'remake', 'LLM の応答を読めませんでした'],
    [error(500, 'incident_llm_generate_error'), 'remake', '生成に失敗しました。生成した文はありません'],
    [error(422, 'incident_llm_no_grounded_text'), 'remake', '問題が無かったという意味ではありません'],
    [error(404, 'incident_gone'), 'remake', 'インシデントが見つかりません'],
    // 保存の時点の上限: 一時保存を使い LLM も呼んだ後なので作り直させる（PR E2a-0 で符号を分けた）。
    [error(409, 'incident_llm_text_limit_after_generate'), 'remake', '上限（200 件）に達したため、保存していません'],
    [error(404, null, 'Not Found'), 'remake', 'LLM の要約は無効になっています。管理者に確かめてください'],
    // 一時保存を使っていない: プレビューを残す。
    [error(409, 'incident_llm_text_limit'), 'keep', '上限（200 件）'],
    [error(409, 'llm_anonymization_disabled'), 'keep', '匿名化が無効'],
    [error(429, 'incident_llm_generate_busy'), 'keep', '同時に 1 件まで'],
    [error(429, null, null, 20), 'keep', 'チャットと同じ回数の枠'],
    [error(503, 'llm_not_configured'), 'keep', 'LLM が設定されていない'],
    // 応答が確かでない: 再送させずに探す。
    [new NetworkError(new TypeError('Failed to fetch'), true), 'uncertain', ''],
    [error(502, null), 'uncertain', ''],
    // 符号の無い 503 は、文が「LLM が未設定です。」でも応答が確かでないとする（文の一致では見分けない）。
    [error(503, null, 'LLM が未設定です。'), 'uncertain', ''],
    [new DOMException('signal timed out', 'TimeoutError'), 'uncertain', ''],
  ])('断る応答と失敗を、プレビューの扱いごとに分ける（%#）', (err, outcome, text) => {
    const failure = incidentLlmGenerateFailure(err)
    expect(failure.outcome).toBe(outcome)
    expect(failure.message).toContain(text)
    // 機能が無効（404）のときは、作り直しても通らないので作り直しを勧めない。
    if (outcome === 'remake' && !text.includes('管理者')) expect(failure.message).toContain('「送る内容を確かめる」で作り直してください')
  })

  it('429 の待ち時間を書く', () => {
    expect(incidentLlmGenerateFailure(error(429, null, null, 20)).message).toContain('20 秒ほど待って')
  })
})
