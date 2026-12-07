import { ApiError, formatValidationDetail, MUTATION_NETWORK_ERROR_MESSAGE, NetworkError } from '../../../api'

export type ImportApiErrorFormatOptions = {
  /** FastAPI `detail` 文字列の既知キーを日本語に置換する。 */
  apiDetailJa?: Readonly<Record<string, string>>
  /** HTTP 422 時のユーザー向けメッセージ。未指定時は汎用文言。 */
  format422Message?: (detailText: string | null) => string
}

const DEFAULT_422_MESSAGE =
  'サーバーが送信内容を検証できませんでした。送信データの形式と値を確認してください。'

/**
 * `apiPost` が投げる {@link ApiError}（状態コードと応答の `detail`）・{@link NetworkError} を画面向けに整形する。
 */
export function formatImportApiError(err: unknown, options: ImportApiErrorFormatOptions = {}): string {
  if (!(err instanceof Error)) {
    return String(err)
  }
  // 取り込みは変更の要求なので、反映されたかわからないことを伝える（そのままやり直すと二重に取り込みうる）
  if (err instanceof NetworkError || /failed to fetch/i.test(err.message)) {
    return MUTATION_NETWORK_ERROR_MESSAGE
  }
  if (!(err instanceof ApiError)) {
    const raw = err.message
    return `インポートに失敗しました。${raw.length > 200 ? `${raw.slice(0, 200)}…` : raw}`
  }

  const { status, detail } = err
  const detailText = typeof detail === 'string' ? detail : formatValidationDetail(detail)
  const { apiDetailJa, format422Message } = options

  if (detailText && apiDetailJa?.[detailText]) {
    return apiDetailJa[detailText]
  }
  if (status === 422) {
    return format422Message ? format422Message(detailText) : DEFAULT_422_MESSAGE
  }
  if (status === 400 && detailText) {
    return `リクエストを受け付けられませんでした。${detailText}`
  }
  if (status >= 500 || status === 429) {
    return 'サーバー側でエラーが発生しました。しばらくしてから再度お試しください。'
  }
  return `インポートに失敗しました。${err.message}`
}
