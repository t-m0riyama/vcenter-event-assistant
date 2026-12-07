import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { SeverityBadge } from './badges'

describe('SeverityBadge', () => {
  it.each([
    ['critical', 'クリティカル', 'critical'], ['error', 'エラー', 'error'], [' WARNING ', '警告', 'warning'],
    ['info', '情報', 'info'],
  ])('shows %j with the timeline word %s and the %s style', (severity, label, style) => {
    render(<SeverityBadge severity={severity} />)
    expect(screen.getByText(label)).toHaveClass('badge', `badge--${style}`)
  })

  it.each([
    ['  CRIT  ', 'critical'], ['panic', 'critical'], ['fatal', 'critical'], ['alert', 'critical'],
    ['emerg', 'critical'], ['Err', 'error'], [' WARN ', 'warning'],
  ])('keeps the log word %j, which has no word of its own, with the %s style', (severity, style) => {
    render(<SeverityBadge severity={severity} />)
    expect(screen.getByText(severity.trim())).toHaveClass('badge', `badge--${style}`)
  })

  it('uses the neutral badge for unknown values and a dash for whitespace', () => {
    render(<><SeverityBadge severity="custom" /><SeverityBadge severity="debug" /><SeverityBadge severity=" " /></>)
    expect(screen.getByText('custom').className).toBe('badge')
    expect(screen.getByText('debug').className).toBe('badge')
    expect(screen.getByText('—')).toBeInTheDocument()
  })
})
