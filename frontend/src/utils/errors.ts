/** 応答が届かなかったとき（通信の切断・サーバーの停止など）の文言。api.ts の NetworkError も使う。 */
export const NETWORK_ERROR_MESSAGE =
  'サーバーと通信できませんでした。ネットワークの接続とサーバーの状態を確認し、時間をおいて再度お試しください。'

/** ブラウザごとの fetch の通信断の文言（Chromium・Safari・Firefox）。 */
const FETCH_FAILURE = /^(Failed to fetch|Load failed|NetworkError when attempting to fetch resource\.?)$/

/**
 * Normalizes thrown values or API errors to a user-facing string.
 * api.ts を通らない fetch の通信断（TypeError）も日本語の文言にする。
 */
export function toErrorMessage(e: unknown): string {
  if (e instanceof TypeError && FETCH_FAILURE.test(e.message)) return NETWORK_ERROR_MESSAGE
  return e instanceof Error ? e.message : String(e)
}
