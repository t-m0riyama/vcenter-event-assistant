/**
 * 重大度（イベント・ログ・通知・インシデント・タイムライン）の表示の語。画面ごとに英語と日本語が
 * 分かれないよう、ここで 1 か所にまとめる（Issue #550）。CSV の出力や API に渡す値は変えない。
 *
 * vCenter アラームの red/yellow（重大・警告）は別の概念なので、ここには含めない（Issue #510）。
 * タイムラインのレベル（LEVEL_LABELS）にもこの表を代入しているので、4 語より増やさない。
 */
export const SEVERITY_LABELS = {
  critical: 'クリティカル',
  error: 'エラー',
  warning: '警告',
  info: '情報',
} as const satisfies Record<string, string>

export type SeverityLabelKey = keyof typeof SEVERITY_LABELS

/** 略語。色・順位も同じ扱い（components/badges.tsx、バックエンドの log_patterns/severity.py）。 */
const SEVERITY_ALIASES: Readonly<Record<string, SeverityLabelKey>> = {
  warn: 'warning',
  err: 'error',
  crit: 'critical',
}

function labelKey(key: string): SeverityLabelKey | undefined {
  if (Object.hasOwn(SEVERITY_LABELS, key)) return key as SeverityLabelKey
  return Object.hasOwn(SEVERITY_ALIASES, key) ? SEVERITY_ALIASES[key] : undefined
}

/**
 * 重大度の値を画面の語にする。大文字小文字と前後の空白は区別しない。
 * 対応する語の無い値（panic・fatal・debug などのログの語や、プラグインの独自の値）は、元の値のまま返す。
 */
export function severityLabel(value: string): string {
  const trimmed = value.trim()
  const key = labelKey(trimmed.toLowerCase())
  return key ? SEVERITY_LABELS[key] : trimmed
}

const VALUE_BY_LABEL: ReadonlyMap<string, SeverityLabelKey> = new Map(
  (Object.entries(SEVERITY_LABELS) as [SeverityLabelKey, string][]).map(([value, label]) => [label, value]),
)

/**
 * 重大度の絞り込みの入力を API に渡す値にする。入力が表示の語と一致したら英語の値に直し、
 * それ以外（英語の値や語の一部）は空白を除いてそのまま渡す（部分一致は英語の値に対して行う）。
 */
export function severityFilterValue(input: string): string {
  const trimmed = input.trim()
  return VALUE_BY_LABEL.get(trimmed) ?? trimmed
}
