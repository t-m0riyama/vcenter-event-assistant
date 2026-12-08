import { useState } from 'react'
import {
  describeTimelineCopy,
  useTimelineConditionShare,
  type SharedTimelineCondition,
  type TimelineCopyResult,
} from '../hooks/timelineConditionShare'
import { ButtonWithDisabledReason } from './ButtonWithDisabledReason'

/** 4 つのタブで同じ文言にする（Issue #549）。 */
export const USE_TIMELINE_CONDITION_LABEL = 'タイムラインの条件を使う'

/**
 * 「タイムラインの条件を使う」ボタンと、写した項目の知らせ（1 行、`aria-live="polite"`）。知らせは置かれた
 * 条件の欄の最後の行（横幅いっぱい）に出し、押す前は場所を取らない（`toolbar.css`）。
 * 押すと、タイムラインで読み込んでいる条件を `onApply` に渡す。タブはそれを自分の条件に写して読み込み、
 * 写した項目と写せなかった項目を返す。押さない限り、タブの条件には触らない。
 */
export function UseTimelineConditionButton({
  onApply,
  placement = 'below',
}: {
  onApply: (condition: SharedTimelineCondition) => TimelineCopyResult
  /**
   * 押せない理由と知らせの置き場所。条件の欄の 1 行目の高さを変えないよう、タブごとに選ぶ。
   * `below`: ボタンの下（1 行目に見出し付きの入力があり縦に余裕がある欄）。
   * `beside`: ボタンの右（1 行目がボタンの高さで、横に余裕がある欄）。
   */
  placement?: 'below' | 'beside'
}) {
  const share = useTimelineConditionShare()
  // 知らせは、押したときのタイムラインの条件に結び付ける（条件が変わったら古い知らせを出さない）。
  // `presses` は押した回数。同じ文面でも読み上げられるよう、回ごとに末尾の空白（NBSP）の有無を替える
  // （一度空にしてから入れると、空の間に知らせの行が消えて欄の高さが揺れるため）
  const [notice, setNotice] = useState<{ share: typeof share; text: string; presses: number } | null>(null)
  const reason = share.status === 'none'
    ? 'タイムラインを読み込むと使えます'
    : share.status === 'saved'
      ? 'タイムラインは保存結果の表示中です'
      : undefined
  return (
    <span className={`use-timeline-condition use-timeline-condition--${placement}`}>
      <ButtonWithDisabledReason
        type="button"
        className="btn btn--gray"
        reason={reason}
        onClick={() => {
          if (share.status !== 'loaded') return
          const result = onApply(share.condition)
          const presses = (notice?.presses ?? 0) + 1
          setNotice({ share, text: describeTimelineCopy(result), presses })
          // 結果があとで決まるなら、決まった結果で直す（その間に押し直していたら直さない）
          void result.settled?.then((settled) => {
            setNotice((previous) => previous && previous.presses === presses
              ? { ...previous, text: describeTimelineCopy(settled) }
              : previous)
          })
        }}
      >
        {USE_TIMELINE_CONDITION_LABEL}
      </ButtonWithDisabledReason>
      {/* 領域は空のまま常に置き、最初の知らせも読み上げられるようにする */}
      <span className="toolbar__meta use-timeline-condition__notice" aria-live="polite" aria-atomic="true">
        {notice?.share === share ? `${notice.text}${notice.presses % 2 === 0 ? '\u00A0' : ''}` : ''}
      </span>
    </span>
  )
}
