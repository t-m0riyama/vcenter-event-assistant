/** 本文に中身のある行が無いときの見出し。 */
export const EMPTY_LOG_LINE = '（本文なし）'

/**
 * ログの本文の見出し。最初の中身のある行（空白だけの行は飛ばす）を、コードポイントで `max` 文字までにする。
 * サロゲートペア（絵文字など）を途中で切らない。`ellipsis` なら、切ったときに末尾を「…」にして `max` 文字に収める。
 */
export function logHeadline(message: string, max: number, ellipsis = false): string {
  const line = message.split('\n').find((text) => text.trim() !== '')
  if (line === undefined) return EMPTY_LOG_LINE
  const chars = Array.from(line)
  if (chars.length <= max) return line
  return ellipsis ? `${chars.slice(0, max - 1).join('')}…` : chars.slice(0, max).join('')
}
