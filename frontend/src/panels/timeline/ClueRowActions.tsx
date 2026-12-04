import type { ClueActions, ClueLink } from './clueLinks'

export function ClueRowActions({ link, highlight, description }: {
  link: ClueLink | undefined
  highlight: ClueActions['highlight']
  description?: string
}) {
  if (!link) return null
  const { primary, related, missingAtLimit } = link
  const label = primary.length === 1 ? '一覧の行へ移動' : `一覧の該当行を強調（${primary.length} 行）`
  const relatedLabel = primary.length
    ? `ほかに同じ対象・同じ時間帯の行が ${related.length} 行`
    : `同じ対象・同じ時間帯の行（${related.length} 行）を強調`
  const unlisted = link.kind === 'signal' ? 'この出来事は' : '該当する行は'
  const context = description ?? link.description
  return (
    <>
      {primary.length > 0 && (
        <button
          type="button"
          className="btn btn--gray timeline-highlights__link"
          aria-label={context ? `${label}（${context}）` : undefined}
          onClick={() => highlight(link, false)}
        >
          {label}
        </button>
      )}
      {related.length > 0 && (
        <button
          type="button"
          className="btn btn--gray timeline-highlights__link"
          aria-label={context ? `${relatedLabel}（${context}）` : undefined}
          onClick={() => highlight(link, true)}
        >
          {relatedLabel}
        </button>
      )}
      {missingAtLimit && <span className="hint">{unlisted}表示件数の上限により一覧に含まれていません。</span>}
    </>
  )
}
