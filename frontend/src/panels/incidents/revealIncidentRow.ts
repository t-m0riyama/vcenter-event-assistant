export type IncidentRowKind = 'event' | 'alert' | 'log' | 'snapshot' | 'diagnostic' | 'entry'

/** インシデントの詳細の行の要素の ID。同じ画面に複数の詳細を残すことがあるので、インシデントの ID を含める。 */
export const incidentRowId = (incidentId: string, kind: IncidentRowKind, id: number) => `incident-${incidentId}-${kind}-${id}`

/** 詳細の行へフォーカスを移し、フォーカスがある間だけ強調する（IncidentsPanel.css の `[data-revealed]`）。 */
export function revealIncidentRow(rowId: string): void {
  const row = document.getElementById(rowId)
  if (!row) return
  row.focus({ preventScroll: true })
  row.scrollIntoView({ block: 'nearest' })
  // 隠れた画面などでフォーカスを移せなければ、外すきっかけ（blur）が来ないので、印を付けない。
  if (document.activeElement !== row) return
  row.dataset.revealed = ''
  row.addEventListener('blur', () => { delete row.dataset.revealed }, { once: true })
}
