/** 「期間中のアラーム」の HTML の ID。グラフの帯の「ほか n 件」から開いて移る。 */
export const ALARM_HISTORY_ID = 'timeline-alarm-history'

/** 畳まれた「期間中のアラーム」を開いて、そこへ移る。 */
export function openAlarmHistory(): void {
  const details = document.getElementById(ALARM_HISTORY_ID)
  if (!(details instanceof HTMLDetailsElement)) return
  details.open = true
  details.scrollIntoView?.({ block: 'start' })
  details.querySelector('summary')?.focus()
}

