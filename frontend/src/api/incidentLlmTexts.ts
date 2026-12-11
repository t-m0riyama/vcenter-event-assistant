import { ApiError, apiQuery } from '../api'
import { toErrorMessage } from '../utils/errors'
import type { AppConfig } from './schemas'
import {
  incidentLlmPreviewRequestSchema, incidentLlmPreviewSchema, type IncidentLlmPreviewRequest,
} from './schemas/incidentLlmTexts'

/** 送る内容の確認と生成の操作を出すか。operator 以上で、`GET /config` の `incident_llm_summary_available` が真のときだけ（計画書 7.2）。 */
export function incidentLlmSummaryUsable(config: AppConfig | null, isOperator: boolean): boolean {
  return isOperator && config?.incident_llm_summary_available === true
}

const textsPath = (incidentId: string) => `/api/incidents/${encodeURIComponent(incidentId)}/llm-texts`

/**
 * 送る内容のプレビューを作る。サーバーは一時保存を作るが、同じ利用者・同じインシデントの古いものを置き換えるだけで、
 * 外部へは送らない。このため何も変えない問い合わせ（`apiQuery`）として送る（計画書 4.1）。
 */
export async function previewIncidentLlmText(incidentId: string, body: IncidentLlmPreviewRequest, signal?: AbortSignal) {
  const raw = await apiQuery<unknown>(`${textsPath(incidentId)}/preview`, incidentLlmPreviewRequestSchema.parse(body), { signal })
  return incidentLlmPreviewSchema.parse(raw)
}

/** プレビューの断る応答を、符号（`X-VEA-Error-Code`）と状態ごとの決まった文にする（backend.md 6.2）。 */
export function incidentLlmPreviewErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return toErrorMessage(error)
  switch (error.errorCode) {
    case 'llm_anonymization_disabled':
      return '匿名化が無効のため、送る内容を作れません。管理者に LLM の匿名化の設定を確かめてもらってください。'
    case 'incident_llm_period_unknown':
      return 'インシデントの期間を決められません。インシデントに開始の時刻を入れるか、イベントなどを紐付けてから作り直してください。'
    case 'incident_llm_no_targets':
      return '紐付いた対象がありません。「対象を絞らない」で作るか、対象のあるイベントや通知をインシデントに紐付けてください。'
  }
  if (error.status === 404) {
    return error.detail === 'Incident not found'
      ? 'インシデントが見つかりません。削除された可能性があります。一覧を読み直してください。'
      : 'LLM の要約は無効になっています。'
  }
  if (error.status === 503) {
    return error.detail === 'LLM が未設定です。'
      ? 'LLM が設定されていないため、送る内容を作れません。'
      : '集計の処理が混み合っています。タイムラインの読み込みと同じ枠を使うので、読み込みが終わってから再度お試しください。'
  }
  if (error.status === 429) {
    const wait = error.retryAfterSeconds !== null ? `${Math.ceil(error.retryAfterSeconds)} 秒ほど` : 'しばらく'
    return `要求が多すぎます。タイムラインの読み込みや調査資料の出力と同じ回数の枠を使っています。${wait}待ってから再度お試しください。`
  }
  return error.message
}
