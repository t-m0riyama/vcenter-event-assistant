import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { FakeIntersectionObserver, fireIntersection } from '../../test/fakeIntersectionObserver'
import { useStuckHeader } from './useStuckHeader'

function Harness({ active = true }: { active?: boolean }) {
  const { topSentinelRef, bottomSentinelRef, stuck, pinned, togglePinned } = useStuckHeader(active)
  return (
    <div>
      <div data-testid="top" ref={topSentinelRef} />
      <p data-testid="state">{`${stuck ? 'stuck' : 'top'}${pinned ? ' pinned' : ''}`}</p>
      <div data-testid="bottom" ref={bottomSentinelRef} />
      <button type="button" onClick={togglePinned}>toggle</button>
    </div>
  )
}

const state = () => screen.getByTestId('state').textContent
const top = () => screen.getByTestId('top')
const bottom = () => screen.getByTestId('bottom')
/** 見出しの下端の番兵が、固定のタブの裏（画面の上）へ出た。 */
const scrollPastHeader = () => fireIntersection(bottom(), { isIntersecting: false, top: -20 })
/** 見出しの上端の番兵が、見える位置に戻った（ページの上端に戻った）。 */
const backToTop = () => fireIntersection(top(), { isIntersecting: true, top: 10 })

describe('useStuckHeader', () => {
  beforeEach(() => {
    FakeIntersectionObserver.reset()
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('見出しの下端の番兵が画面の上へ出たら固定とし、上端の番兵が見えたら戻す', () => {
    render(<Harness />)
    expect(state()).toBe('top')
    scrollPastHeader()
    expect(state()).toBe('stuck')
    backToTop()
    expect(state()).toBe('top')
  })

  it('下端の番兵が画面の下にあるだけでは固定としない', () => {
    render(<Harness />)
    fireIntersection(bottom(), { isIntersecting: false, top: 900 })
    expect(state()).toBe('top')
  })

  it('縮んで下端の番兵がまた見えても、上端の番兵が見えるまでは固定のまま（ばたつかない）', () => {
    render(<Harness />)
    scrollPastHeader()
    // 縮んだ分だけページの位置が補正され、下端の番兵が画面に入った。
    fireIntersection(bottom(), { isIntersecting: true, top: 60 })
    expect(state()).toBe('stuck')
    // 上端の番兵はまだ画面の上にある。
    fireIntersection(top(), { isIntersecting: false, top: -60 })
    expect(state()).toBe('stuck')
  })

  it('押して開いた状態はスクロールを続けても保ち、ページの上端に戻ると解除する', () => {
    render(<Harness />)
    scrollPastHeader()
    fireEvent.click(screen.getByRole('button', { name: 'toggle' }))
    expect(state()).toBe('stuck pinned')
    // スクロールを続けても（下端の番兵がまた出入りしても）閉じない。
    fireIntersection(bottom(), { isIntersecting: true, top: 30 })
    scrollPastHeader()
    fireIntersection(top(), { isIntersecting: false, top: -400 })
    expect(state()).toBe('stuck pinned')
    backToTop()
    expect(state()).toBe('top')
    // もう一度固定されたら、縮んだ状態から始める。
    scrollPastHeader()
    expect(state()).toBe('stuck')
  })

  it('もう一度押すと縮んだ状態に戻す', () => {
    render(<Harness />)
    scrollPastHeader()
    const toggle = screen.getByRole('button', { name: 'toggle' })
    fireEvent.click(toggle)
    fireEvent.click(toggle)
    expect(state()).toBe('stuck')
  })

  it('タブを隠している間は見ない（固定としない）', () => {
    const { rerender } = render(<Harness active={false} />)
    expect(FakeIntersectionObserver.instances).toHaveLength(0)
    expect(state()).toBe('top')
    rerender(<Harness active />)
    scrollPastHeader()
    expect(state()).toBe('stuck')
    rerender(<Harness active={false} />)
    expect(FakeIntersectionObserver.instances).toHaveLength(0)
    expect(state()).toBe('top')
  })

  it('IntersectionObserver が無い環境では縮めない', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    render(<Harness />)
    expect(state()).toBe('top')
  })
})
