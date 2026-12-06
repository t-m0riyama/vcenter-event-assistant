import { toErrorMessage } from '../../utils/errors'

/** 設定の画面に出す失敗の文言。応答の detail の取り出しと整形は api.ts が済ませている。 */
export function errorText(error: unknown) {
  return toErrorMessage(error)
}
