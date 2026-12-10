import { useContext, type ReactNode } from 'react'

import { buildExplainHandoff, explainAriaLabel, explainRange, type ExplainSubject } from '../hooks/explainInChat'
import { ExplainInChatContext } from './explainInChatContext'

const TITLE = '種別・対象・時刻を入れた質問の下書きを付けて、チャットを開きます。送信するまで LLM には送りません。'

/**
 * 「この出来事を説明させる」（Issue #557）。出来事の前後の期間・vCenter・質問の下書きを付けてチャットを開く。
 * チャットを使えない利用者（{@link ExplainInChatContext} が null）と、時刻が読めない・期間が 90 日を超える出来事には何も描かない。
 * 描画では出すかどうかだけを決め、下書きは押したときに組み立てる。読み上げの名前（種別・対象・時刻）もここで組み立てる。
 */
export function ExplainInChatButton({
  subject,
  timeZone,
  className = 'timeline-link',
  describedBy,
  children = 'この出来事を説明させる',
}: {
  subject: ExplainSubject
  timeZone: string
  className?: string
  describedBy?: string
  children?: ReactNode
}) {
  const open = useContext(ExplainInChatContext)
  if (!open || !explainRange(subject)) return null
  return (
    <button
      type="button"
      className={className}
      aria-label={explainAriaLabel(subject, timeZone)}
      aria-describedby={describedBy}
      title={TITLE}
      onClick={() => {
        const handoff = buildExplainHandoff(subject, timeZone)
        if (handoff) open(handoff)
      }}
    >
      {children}
    </button>
  )
}
