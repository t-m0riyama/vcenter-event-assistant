import type { ClueActions, ClueLink } from './clueLinks'

/**
 * 手掛かりのカードから一覧の行へ移る・強調する操作。
 * `withRelated` が偽なら「同じ対象・同じ時間帯の行」の操作を出さない（検知のまとまり。メンバーの行の全部を強調すれば足りる）。
 */
export function ClueRowActions({ link, highlight, description, withRelated = true }: {
  link: ClueLink | undefined
  highlight: ClueActions['highlight']
  description?: string
  withRelated?: boolean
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
      {withRelated && related.length > 0 && (
        <button
          type="button"
          className="btn btn--gray timeline-highlights__link"
          aria-label={context ? `${relatedLabel}（${context}）` : undefined}
          onClick={() => highlight(link, true)}
        >
          {relatedLabel}
        </button>
      )}
      {missingAtLimit && (
        <span className="hint">
          {primary.length > 0
            ? '一部の行は、表示件数の上限により一覧に含まれていません。'
            : `${unlisted}表示件数の上限により一覧に含まれていません。`}
        </span>
      )}
    </>
  )
}
