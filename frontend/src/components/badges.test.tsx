import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { SeverityBadge } from './badges'

describe('SeverityBadge', () => {
  it.each([
    ['critical', 'クリティカル', 'critical'], ['error', 'エラー', 'error'], [' WARNING ', '警告', 'warning'],
    ['info', '情報', 'info'], ['  CRIT  ', 'クリティカル', 'critical'], ['Err', 'エラー', 'error'],
    [' WARN ', '警告', 'warning'],
  ])('%j をタイムラインと同じ語 %s と %s の色で出す', (severity, label, style) => {
    render(<SeverityBadge severity={severity} />)
    expect(screen.getByText(label)).toHaveClass('badge', `badge--${style}`)
  })

  it.each([
    ['panic', 'critical'], ['fatal', 'critical'], ['alert', 'critical'], ['emerg', 'critical'],
  ])('語の無いログの語 %j は元の値のまま %s の色で出す', (severity, style) => {
    render(<SeverityBadge severity={severity} />)
    expect(screen.getByText(severity)).toHaveClass('badge', `badge--${style}`)
  })

  it('未知の値は中立の色で元の値を出し、空白だけなら「—」を出す', () => {
    render(<><SeverityBadge severity="custom" /><SeverityBadge severity="debug" /><SeverityBadge severity=" " /></>)
    expect(screen.getByText('custom').className).toBe('badge')
    expect(screen.getByText('debug').className).toBe('badge')
    expect(screen.getByText('—')).toBeInTheDocument()
  })
})
