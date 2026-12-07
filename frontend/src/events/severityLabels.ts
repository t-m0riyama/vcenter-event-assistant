/**
 * 重大度（イベント・ログ・通知・インシデント・タイムライン）の表示の語。画面ごとに英語と日本語が
 * 分かれないよう、ここで 1 か所にまとめる（Issue #550）。CSV の出力や絞り込みの値は変えない。
 *
 * vCenter アラームの red/yellow（重大・警告）は別の概念なので、ここには含めない（Issue #510）。
 */
export const SEVERITY_LABELS = {
  critical: 'クリティカル',
  error: 'エラー',
  warning: '警告',
  info: '情報',
} as const satisfies Record<string, string>

export type SeverityLabelKey = keyof typeof SEVERITY_LABELS

/**
 * 重大度の値を画面の語にする。大文字小文字と前後の空白は区別しない。
 * 対応する語の無い値（warn・panic・debug などのログの語や、プラグインの独自の値）は、元の値のまま返す。
 */
export function severityLabel(value: string): string {
  const trimmed = value.trim()
  const key = trimmed.toLowerCase()
  return Object.hasOwn(SEVERITY_LABELS, key) ? SEVERITY_LABELS[key as SeverityLabelKey] : trimmed
}
