import { ZodError } from 'zod'

import { ApiError, apiDelete, apiGet, apiPost, apiQuery } from '../api'
import { anySignal, timeoutSignal } from '../utils/abortSignals'
import { toErrorMessage } from '../utils/errors'
import type { AppConfig } from './schemas'
import {
  incidentLlmGeneratedSchema, incidentLlmGenerateRequestSchema, incidentLlmPreviewRequestSchema, incidentLlmPreviewSchema,
  incidentLlmTextAcrossPageSchema, incidentLlmTextSchema, incidentLlmTextSummarySchema, type IncidentLlmGenerateRequest,
  type IncidentLlmPreviewRequest, type IncidentLlmTextAcrossPage,
} from './schemas/incidentLlmTexts'

/**
 * 送る内容の確認と生成の操作を出すか。operator 以上で、`GET /config` の `incident_llm_summary_available` が真で、
 * 時間切れ（`incident_llm_summary_timeout_seconds`）を返すときだけ（計画書 7.2・9.6）。出さないときは null。
 */
export function incidentLlmSummarySettings(config: AppConfig | null, isOperator: boolean): { timeoutSeconds: number } | null {
  const timeoutSeconds = config?.incident_llm_summary_timeout_seconds
  if (!isOperator || config?.incident_llm_summary_available !== true || timeoutSeconds === undefined) return null
  return { timeoutSeconds }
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

/** プレビューを LLM に送って文を作り、保存する（変更の要求。計画書 9.6）。送るのはプレビューの ID と指紋だけ。 */
export async function generateIncidentLlmText(incidentId: string, body: IncidentLlmGenerateRequest, signal?: AbortSignal) {
  const raw = await apiPost<unknown>(textsPath(incidentId), incidentLlmGenerateRequestSchema.parse(body), undefined, signal)
  return incidentLlmGeneratedSchema.parse(raw)
}

/** インシデントの保存した文の要点（新しい順）。 */
export async function listIncidentLlmTexts(incidentId: string, signal?: AbortSignal) {
  const raw = await apiGet<unknown>(textsPath(incidentId), signal)
  return incidentLlmTextSummarySchema.array().parse((raw as { items?: unknown } | null)?.items)
}

/**
 * インシデントをまたぐ保存した文の一覧（新しい順。`cursor` は前のページの `next_cursor`）。
 * 経路の無い古いサーバー（404）では null を返す。
 */
export async function listIncidentLlmTextsAcross(cursor: string | null, signal?: AbortSignal): Promise<IncidentLlmTextAcrossPage | null> {
  const query = cursor === null ? '' : `?${new URLSearchParams({ cursor })}`
  try {
    return incidentLlmTextAcrossPageSchema.parse(await apiGet<unknown>(`/api/incident-llm-texts${query}`, signal))
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
}

/** 保存した文の 1 件（本文と根拠）。 */
export async function getIncidentLlmText(incidentId: string, textId: number, signal?: AbortSignal) {
  return incidentLlmTextSchema.parse(await apiGet<unknown>(`${textsPath(incidentId)}/${textId}`, signal))
}

/** 保存した文の 1 件を消す（admin）。経過や要約欄に写した文は残る。 */
export const deleteIncidentLlmText = (incidentId: string, textId: number) => apiDelete(`${textsPath(incidentId)}/${textId}`)

/**
 * 集計の枠の取り合い（`aggregation_busy` の 503。タイムラインの読み込みや自動更新と重なった）か。
 * LLM が未設定の 503（`llm_not_configured`）と、符号の無い 503 は真にならない。
 */
export function isAggregationBusy(error: unknown): boolean {
  return error instanceof ApiError && error.status === 503 && error.errorCode === 'aggregation_busy'
}

/** 保存した文の一覧・1 件・プレビューを読む要求を待つ時間（frontend.md の時間切れ）。 */
export const INCIDENT_LLM_READ_TIMEOUT_MS = 30_000
export const incidentLlmReadSignal = (signal: AbortSignal) => anySignal([signal, timeoutSignal(INCIDENT_LLM_READ_TIMEOUT_MS)])
const READ_TIMEOUT = '30 秒以内に応答がありませんでした。'
/** 応答の形が合わない（`input_sha256`・`server_time` を返さない古いサーバー）。検査の細目は出さない。 */
export const INCIDENT_LLM_OLD_SERVER = 'サーバーの版が古いため、この機能は使えません。管理者にサーバーの更新を確かめてもらってください。'

/** 読む要求（一覧・1 件）の失敗の文。時間切れと応答の形の違いは、決まった文にする。 */
export function incidentLlmReadErrorMessage(error: unknown): string {
  if (error instanceof DOMException && error.name === 'TimeoutError') return READ_TIMEOUT
  if (error instanceof ZodError) return INCIDENT_LLM_OLD_SERVER
  return toErrorMessage(error)
}

const anonymizationDisabled = '匿名化が無効のため、送る内容を作れません。管理者に LLM の匿名化の設定を確かめてもらってください。'
const llmUnset = 'LLM が設定されていないため、送る内容を作れません。'
/** 画面を開いた後に機能が無効にされた（404）。設定を読み直すまで区画は出たままなので、管理者に確かめてもらう。 */
const featureDisabled = 'LLM の要約は無効になっています。管理者に確かめてください。'

/** プレビューの断る応答を、符号（`X-VEA-Error-Code`）と状態ごとの決まった文にする（backend.md 6.2）。 */
export function incidentLlmPreviewErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return incidentLlmReadErrorMessage(error)
  switch (error.errorCode) {
    case 'llm_anonymization_disabled':
      return anonymizationDisabled
    case 'incident_llm_period_unknown':
      return 'インシデントの期間を決められません。インシデントに開始の時刻を入れるか、イベントなどを紐付けてから作り直してください。'
    case 'incident_llm_no_targets':
      return '紐付いた対象がありません。「対象を絞らない」で作るか、対象のあるイベントや通知をインシデントに紐付けてください。'
  }
  if (error.status === 404) {
    return error.detail === 'Incident not found'
      ? 'インシデントが見つかりません。削除された可能性があります。一覧を読み直してください。'
      : featureDisabled
  }
  if (error.status === 503) {
    return error.errorCode === 'llm_not_configured'
      ? llmUnset
      : '集計の処理が混み合っています。タイムラインの読み込みと同じ枠を使うので、読み込みが終わってから再度お試しください。'
  }
  if (error.status === 429) {
    return `要求が多すぎます。タイムラインの読み込みや調査資料の出力と同じ回数の枠を使っています。${waitText(error)}待ってから再度お試しください。`
  }
  return error.message
}

const waitText = (error: ApiError) =>
  error.retryAfterSeconds !== null ? `${Math.ceil(error.retryAfterSeconds)} 秒ほど` : 'しばらく'

/**
 * 生成の失敗の扱い。`keep` はプレビューを残す（一時保存を使っていない）、`remake` はプレビューを捨てて作り直させる
 * （使った・使えない）、`uncertain` は応答が確かでない（通信の切断・画面の時間切れ・符号の無い 5xx）ので、
 * 同じ画面から再送させず、保存した文を探す（frontend.md の取り消せない操作）。
 */
export type IncidentLlmGenerateFailure = { outcome: 'keep' | 'remake' | 'uncertain'; message: string }

const REMAKE = '「送る内容を確かめる」で作り直してください。'
const NOTHING = '生成した文はありません。'
/** 一時保存を使った後の断る応答（サーバーの `FAILURE_MESSAGES` と同じ符号）。 */
const REMAKE_MESSAGES: Record<string, string> = {
  preview_expired: 'プレビューの期限が切れたか、すでに使われています。',
  incident_llm_input_too_large: '送る内容が入力の上限を超えています。「紐付いた対象に絞る」などで減らしてから、',
  incident_llm_timeout: `LLM の応答が時間内に返りませんでした。${NOTHING}`,
  incident_llm_failed: `LLM の呼び出しに失敗しました。${NOTHING}`,
  incident_llm_invalid_output: `LLM の応答を読めませんでした。${NOTHING}`,
  incident_llm_generate_error: `生成に失敗しました。${NOTHING}`,
  incident_llm_no_grounded_text: '根拠の行を示せる文を LLM が返さなかったため、保存しませんでした。問題が無かったという意味ではありません。',
  incident_gone: 'インシデントが見つかりません。削除された可能性があります。',
  incident_llm_text_limit_after_generate:
    '生成した文を保存する前に、このインシデントの文が上限（200 件）に達したため、保存していません。古い文を削除してから（削除は admin の操作です）、',
}

export function incidentLlmGenerateFailure(error: unknown): IncidentLlmGenerateFailure {
  if (!(error instanceof ApiError) || (error.status >= 500 && error.errorCode === null)) {
    return { outcome: 'uncertain', message: '' }
  }
  const code = error.errorCode ?? ''
  if (code in REMAKE_MESSAGES) return { outcome: 'remake', message: `${REMAKE_MESSAGES[code]}${REMAKE}` }
  if (code === 'incident_llm_text_limit') {
    return { outcome: 'keep', message: 'このインシデントの保存した文が上限（200 件）に達しているため、生成できません。古い文の削除が必要です（削除は admin の操作です）。' }
  }
  if (code === 'llm_anonymization_disabled') return { outcome: 'keep', message: anonymizationDisabled }
  if (code === 'incident_llm_generate_busy') {
    return { outcome: 'keep', message: 'ほかの生成を実行中です（同じ利用者の生成は同時に 1 件まで）。終わってから再度お試しください。' }
  }
  if (error.status === 429) {
    return {
      outcome: 'keep',
      message: `要求が多すぎます。生成はチャットと同じ回数の枠（1 分あたり）を使っています。${waitText(error)}待ってから再度お試しください。`,
    }
  }
  if (code === 'llm_not_configured') return { outcome: 'keep', message: llmUnset.replace('送る内容を作れません', '生成できません') }
  if (error.status === 404) return { outcome: 'remake', message: featureDisabled }
  return { outcome: error.status >= 500 ? 'remake' : 'keep', message: error.message }
}
