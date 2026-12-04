import { scrollTimelineTarget } from '../timeline/timelineScroll'

/** 「選択期間のアラーム」の HTML の ID。グラフの帯の「ほか n 件」から開いて移る。 */
export const ALARM_HISTORY_ID = 'timeline-alarm-history'

/** 畳まれた「選択期間のアラーム」を開いて、そこへ移る。 */
export function openAlarmHistory(): void {
  const details = document.getElementById(ALARM_HISTORY_ID)
  if (!(details instanceof HTMLDetailsElement)) return
  details.open = true
  scrollTimelineTarget(details, 'start')
  details.querySelector('summary')?.focus({ preventScroll: true })
}
