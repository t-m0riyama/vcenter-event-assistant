/** 匿名化のトークン（`__LM_<区分>_<番号>__`。サーバーの `LLM_TOKEN_RE` と同じ形）。 */
const TOKEN = /(__LM_[A-Z]+_[0-9]+__)/
const IS_TOKEN = /^__LM_[A-Z]+_[0-9]+__$/

/** チャットの送信前のプレビューで使っていた印の見た目（そのまま移した）。 */
const TOKEN_STYLE = {
  backgroundColor: 'var(--color-primary-fill)',
  color: 'var(--color-on-primary)',
  padding: '2px 4px',
  borderRadius: '4px',
  fontWeight: 'bold',
} as const

/**
 * LLM に送る文を、トークンだけ印で囲んで出す（チャットとインシデントの送る前の確認で共通）。
 * 文字は React の文字列として出すので、HTML や Markdown は解釈しない。
 */
export function AnonymizedText({ text }: { text: string }) {
  return text.split(TOKEN).map((part, i) => IS_TOKEN.test(part)
    ? <mark key={i} className="anonymized-token" style={TOKEN_STYLE}>{part}</mark>
    : part)
}
