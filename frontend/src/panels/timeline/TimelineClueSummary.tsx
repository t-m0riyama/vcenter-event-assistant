import type { TimelineHighlights } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { clueSummaryText, type PatternSummaryOptions } from './clueSummary'

/**
 * 調査の見出しの直下の、手掛かりの 1 行の要約（Issue #544）。固定の見出しの外に置き、見出しの高さを増やさない。
 * 期間全体の手掛かり（`/view` の応答の highlights）から作り、取得は増やさない。押すと手掛かりの区画へ移る。
 * 読み込み中・失敗・結果なしでも同じ高さの 1 行を出し、読み込みの前後で高さを跳ねさせない。
 */
export function TimelineClueSummary({ highlights, loading, failed, options, periodWide = false, timeZone, onOpen }: {
  /** 表示中の結果の手掛かり。結果が無ければ null。 */
  highlights: TimelineHighlights | null
  loading: boolean
  failed: boolean
  options: PatternSummaryOptions & { hasCollectedSources?: boolean }
  /**
   * 手掛かりの区画がアラームの手掛かりを出しているか。要約は期間全体のものなので、「（期間全体）」と添えて食い違いを避ける。
   * 押したときは、呼び出し側が期間全体の手掛かりに戻してから移す。
   */
  periodWide?: boolean
  timeZone: string
  onOpen: () => void
}) {
  const busy = loading
  let content
  if (failed) {
    content = <p className="timeline-clue-summary__text">読み込みに失敗したため、手掛かりはまだありません。</p>
  } else if (!highlights) {
    content = <p className="timeline-clue-summary__text">{loading ? '手掛かりを読み込み中…' : '読み込むと手掛かりの要約が出ます。'}</p>
  } else {
    const text = clueSummaryText(highlights, options, (iso) => formatIsoInTimeZone(iso, timeZone))
    const parts = [
      text.patternNames ? `${text.patterns}（${text.patternNames}）` : text.patterns,
      text.firstSignal,
      text.topEntity,
    ].filter(Boolean)
    const scope = periodWide ? '（期間全体）' : ''
    const label = `手掛かりを見る${scope}: ${parts.join('・')}${loading ? '（前の結果）' : ''}`
    content = (
      <button type="button" className="timeline-clue-summary__button" aria-label={label} title={label} onClick={onOpen}>
        <span className="timeline-clue-summary__label" aria-hidden="true">手掛かり{scope}{loading && '（前の結果）'}</span>
        <span className="timeline-clue-summary__item" aria-hidden="true">{text.patterns}</span>
        {text.patternNames && (
          <span className="timeline-clue-summary__names" aria-hidden="true">{text.patternNames}</span>
        )}
        {text.firstSignal && <span className="timeline-clue-summary__item" aria-hidden="true">{text.firstSignal}</span>}
        {text.topEntity && <span className="timeline-clue-summary__item timeline-clue-summary__entity" aria-hidden="true">{text.topEntity}</span>}
      </button>
    )
  }
  return (
    <section className="timeline-clue-summary" aria-label="手掛かりの要約" aria-busy={busy}
      data-loading={busy || undefined}>
      {content}
    </section>
  )
}
