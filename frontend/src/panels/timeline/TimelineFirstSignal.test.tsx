import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { TimelineViewItem } from '../../api/schemas'
import { ClueChronology, FirstSignalCard } from './TimelineHighlights'

const HOST = 'esx01.example.com'
const log = (name: string, ref: TimelineViewItem['ref']): TimelineViewItem => ({
  id: 'log:1', kind: 'log', timestamp_utc: '2026-03-22T00:10:00Z', level: 'error', title: `${HOST} vmkernel`,
  entity_name: name, entity_type: 'host', count: 1, ref: { log_id: 1, ...ref },
})

describe('最初の兆候がログの行のとき、対象名とホストの表記を重ねない（Issue #569）', () => {
  it.each([
    ['対象名と表記が同じ', HOST, { log_host: HOST, log_kind: 'vmkernel' }, `${HOST} vmkernel`, `${HOST} vmkernel`],
    ['項目の無い保存済みの結果', HOST, {}, `${HOST} vmkernel`, `${HOST} vmkernel`],
    // 対象名が表記の先頭と同じ（FQDN で集め、インベントリの名前が短い）でも、別の名前として出す。
    ['対象名と表記が違う', 'esx01', { log_host: HOST, log_kind: 'vmkernel' }, `esx01 / vmkernel（${HOST}）`, `${HOST} vmkernel（esx01）`],
  ])('%s', (_, name, ref, card, chronology) => {
    const first = log(name, ref)
    const { unmount } = render(
      <FirstSignalCard first={first} timeZone="UTC" clueActions={{ find: () => undefined, highlight: vi.fn() }} />,
    )
    expect(screen.getByText(card)).toBeInTheDocument()
    unmount()
    render(<ClueChronology source={{ first_signal: first }} timeZone="UTC" hasUnjudgedClues={false} />)
    expect(screen.getByRole('listitem', { hidden: true }).lastElementChild?.textContent).toBe(chronology)
  })
})
