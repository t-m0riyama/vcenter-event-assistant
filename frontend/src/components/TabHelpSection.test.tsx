import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TabHelpSection } from './TabHelpSection'

describe('TabHelpSection', () => {
  it('renders summary and user guide path', () => {
    render(
      <TabHelpSection
        entry={{
          summary: '【概要】\nテスト要約',
          userGuideDoc: 'docs/userguide/summary.md',
          markerId: 'summary',
        }}
      />,
    )
    expect(screen.getByText(/テスト要約/)).toBeInTheDocument()
    expect(screen.getByText('docs/userguide/summary.md')).toBeInTheDocument()
  })

  it('どのタブでも横断検索とショートカットを案内する（Issue #552）', () => {
    render(<TabHelpSection entry={{ summary: '【概要】\nテスト要約' }} />)
    const note = screen.getByText(/【検索】/)
    expect(note).toHaveTextContent('/')
    expect(note).toHaveTextContent('Ctrl+K')
    expect(note).toHaveTextContent('Shift+Enter')
    expect(screen.getByText('docs/userguide/global-search.md')).toBeInTheDocument()
  })
})
