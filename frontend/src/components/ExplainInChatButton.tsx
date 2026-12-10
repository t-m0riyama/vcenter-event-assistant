import { useContext, type ReactNode } from 'react'

import { buildExplainHandoff, type ExplainSubject } from '../hooks/explainInChat'
import { ExplainInChatContext } from './explainInChatContext'

const TITLE = '種別・対象・時刻を入れた質問の下書きを付けて、チャットを開きます。送信するまで LLM には送りません。'

/**
 * 「この出来事を説明させる」（Issue #557）。出来事の前後の期間・vCenter・質問の下書きを付けてチャットを開く。
 * チャットを使えない利用者（{@link ExplainInChatContext} が null）と、時刻が読めない出来事には何も描かない。
 */
export function ExplainInChatButton({
  subject,
  timeZone,
  className = 'timeline-link',
  ariaLabel,
  describedBy,
  children = 'この出来事を説明させる',
}: {
  subject: ExplainSubject
  timeZone: string
  className?: string
  /** どの出来事の操作か分かる名前（種別・対象・時刻を含める）。 */
  ariaLabel?: string
  describedBy?: string
  children?: ReactNode
}) {
  const open = useContext(ExplainInChatContext)
  if (!open) return null
  const handoff = buildExplainHandoff(subject, timeZone)
  if (!handoff) return null
  return (
    <button
      type="button"
      className={className}
      aria-label={ariaLabel}
      aria-describedby={describedBy}
      title={TITLE}
      onClick={() => open(handoff)}
    >
      {children}
    </button>
  )
}
