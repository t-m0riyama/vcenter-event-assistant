/** 重大度・スコアを一目で判別できるようにする共通バッジ。配色は styles/badges.css。 */
import { severityLabel } from '../events/severityLabels'

const SEVERITY_BADGE_CLASS: Record<string, string> = {
  info: 'badge--info',
  warning: 'badge--warning',
  warn: 'badge--warning',
  error: 'badge--error',
  err: 'badge--error',
  critical: 'badge--critical',
  panic: 'badge--critical',
  fatal: 'badge--critical',
  crit: 'badge--critical',
  alert: 'badge--critical',
  emerg: 'badge--critical',
}

/**
 * 重大度バッジ。文字はタイムラインと同じ語（events/severityLabels.ts）で出し、語の無い値は元の値のまま出す。
 * 未知の値はニュートラル配色、未設定は「—」を表示する。
 */
export function SeverityBadge({ severity }: { severity: string | null | undefined }) {
  const value = severity?.trim()
  if (!value) return <>—</>
  const cls = SEVERITY_BADGE_CLASS[value.toLowerCase()]
  return <span className={cls ? `badge ${cls}` : 'badge'}>{severityLabel(value)}</span>
}

/** スコアバッジ。40 は要注意の既定しきい値（概要タブの表記と揃える）、70 以上を高危険とする。 */
export function ScoreBadge({ score }: { score: number }) {
  const cls =
    score >= 70 ? 'score-badge score-badge--high'
    : score >= 40 ? 'score-badge score-badge--elevated'
    : 'score-badge'
  return <span className={cls}>{score}</span>
}
