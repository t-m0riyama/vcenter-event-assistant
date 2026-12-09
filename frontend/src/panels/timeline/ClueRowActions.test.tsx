import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ClueRowActions } from './ClueRowActions'
import type { ClueLink } from './clueLinks'

function link(primary: number, missingAtLimit: boolean): ClueLink {
  return {
    primary: Array.from({ length: primary }, (_, index) => ({ id: `event:${index}` })),
    related: [],
    missingAtLimit,
    kind: 'patternGroup',
  } as unknown as ClueLink
}

describe('ClueRowActions', () => {
  it('行が 1 つも見つからず上限で切れているときは、該当する行が一覧に無いと知らせる', () => {
    render(<ClueRowActions link={link(0, true)} highlight={() => undefined} />)
    expect(screen.getByText('該当する行は表示件数の上限により一覧に含まれていません。')).toBeVisible()
  })

  it('一部の行だけが見つかっているときは、操作を出したうえで一部が一覧に無いと知らせる（PR #633）', () => {
    render(<ClueRowActions link={link(2, true)} highlight={() => undefined} />)
    expect(screen.getByRole('button', { name: '一覧の該当行を強調（2 行）' })).toBeVisible()
    expect(screen.getByText('一部の行は、表示件数の上限により一覧に含まれていません。')).toBeVisible()
    expect(screen.queryByText(/該当する行は/)).toBeNull()
  })
})
