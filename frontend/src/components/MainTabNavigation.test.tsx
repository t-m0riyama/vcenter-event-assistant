/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { MainTabNavigation } from './MainTabNavigation'

const ITEMS = [
  { id: 'summary', label: '概要' },
  { id: 'timeline', label: 'タイムライン' },
  { id: 'events', label: 'イベント' },
  { id: 'settings', label: '設定' },
] as const

describe('MainTabNavigation', () => {
  it('並びに無い対象の詳細（entity）を表示中は、どのタブにも選択の印を付けない', () => {
    render(<MainTabNavigation items={ITEMS} activeTab="entity" onSelect={vi.fn()} />)
    const nav = screen.getByRole('navigation', { name: 'メインタブ' })
    const trigger = within(nav).getByRole('button', { name: 'タブを切り替え' })
    for (const { label } of ITEMS) {
      const button = within(nav).getByRole('button', { name: label })
      expect(button).not.toHaveAttribute('aria-current')
      expect(button).not.toHaveClass('active')
    }
    expect(trigger).not.toHaveClass('active')

    fireEvent.click(trigger)
    const items = within(screen.getByRole('menu', { name: 'タブを切り替え' })).getAllByRole('menuitemradio')
    expect(items).toHaveLength(ITEMS.length)
    for (const item of items) expect(item).toHaveAttribute('aria-checked', 'false')
  })

  it('並びにあるタブを表示中は、そのタブにだけ印を付ける（比べるための対照）', () => {
    render(<MainTabNavigation items={ITEMS} activeTab="events" onSelect={vi.fn()} />)
    const nav = screen.getByRole('navigation', { name: 'メインタブ' })
    expect(within(nav).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
    expect(within(nav).getByRole('button', { name: '概要' })).not.toHaveAttribute('aria-current')
  })
})
