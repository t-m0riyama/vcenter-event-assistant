/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { publishTimelineConditionShare } from '../hooks/timelineConditionShare'
import { UseTimelineConditionButton, USE_TIMELINE_CONDITION_LABEL } from './UseTimelineConditionButton'

const condition = {
  from: '2026-12-08T01:00:00.000Z',
  to: '2026-12-08T01:30:00.000Z',
  vcenterId: '',
  entity: '',
  entityMoid: null,
  anchor: null,
}

describe('UseTimelineConditionButton', () => {
  it('タイムラインをまだ読み込んでいないときは押せず、理由を添える', () => {
    const onApply = vi.fn()
    render(<UseTimelineConditionButton onApply={onApply} />)
    const button = screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL })
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription('タイムラインを読み込むと使えます')
  })

  it('保存結果の表示中は押せず、理由を添える', () => {
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    render(<UseTimelineConditionButton onApply={vi.fn()} />)
    const button = screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL })
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription('タイムラインは保存結果の表示中です')
  })

  it('押すと読み込み済みの条件を渡し、写した項目を polite で知らせる', () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    const onApply = vi.fn(() => ({ copied: ['期間', 'vCenter'], notCopied: ['起点'] }))
    render(<UseTimelineConditionButton onApply={onApply} />)
    const live = document.querySelector('[aria-live="polite"]')
    expect(live).not.toBeNull()
    expect(live).toHaveTextContent('')
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    expect(onApply).toHaveBeenCalledTimes(1)
    expect(onApply).toHaveBeenCalledWith(condition)
    expect(live).toHaveTextContent('写した: 期間・vCenter ／ 写していない: 起点。')
  })

  it('同じ文面でも押すたびに読み上げられるよう、知らせの中身を替える', () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    render(<UseTimelineConditionButton onApply={() => ({ copied: ['期間'], notCopied: [] })} />)
    const live = document.querySelector('[aria-live="polite"]')!
    const texts: string[] = []
    for (let i = 0; i < 3; i += 1) {
      fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
      texts.push(live.textContent ?? '')
    }
    expect(texts.map((t) => t.trim())).toEqual(['写した: 期間。', '写した: 期間。', '写した: 期間。'])
    expect(texts[1]).not.toBe(texts[0])
    expect(texts[2]).not.toBe(texts[1])
  })

  it('写した結果があとで決まるとき（settled）は、決まった結果で知らせを直す', async () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    let resolveFirst: (r: { copied: string[]; notCopied: string[] }) => void = () => {}
    const first = new Promise<{ copied: string[]; notCopied: string[] }>((resolve) => { resolveFirst = resolve })
    const onApply = vi.fn()
      .mockReturnValueOnce({ copied: ['期間', 'vCenter', '対象'], notCopied: [], settled: first })
      .mockReturnValueOnce({ copied: ['期間'], notCopied: [] })
    render(<UseTimelineConditionButton onApply={onApply} />)
    const live = document.querySelector('[aria-live="polite"]')
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    expect(live).toHaveTextContent('写した: 期間・vCenter・対象。')
    await act(async () => { resolveFirst({ copied: ['期間', 'vCenter'], notCopied: ['対象'] }) })
    expect(live).toHaveTextContent('写した: 期間・vCenter ／ 写していない: 対象。')
  })

  it('次に押したあとで前の結果が決まっても、知らせを戻さない', async () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    let resolveFirst: (r: { copied: string[]; notCopied: string[] }) => void = () => {}
    const first = new Promise<{ copied: string[]; notCopied: string[] }>((resolve) => { resolveFirst = resolve })
    const onApply = vi.fn()
      .mockReturnValueOnce({ copied: ['期間', 'vCenter', '対象'], notCopied: [], settled: first })
      .mockReturnValueOnce({ copied: ['期間'], notCopied: [] })
    render(<UseTimelineConditionButton onApply={onApply} />)
    const live = document.querySelector('[aria-live="polite"]')
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    await act(async () => { resolveFirst({ copied: ['期間', 'vCenter'], notCopied: ['対象'] }) })
    expect(live?.textContent?.trim()).toBe('写した: 期間。')
  })

  it('タイムラインの条件が変わったら、前の知らせを消す', () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    render(<UseTimelineConditionButton onApply={() => ({ copied: ['期間'], notCopied: [] })} />)
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    const live = document.querySelector('[aria-live="polite"]')
    expect(live).toHaveTextContent('写した: 期間。')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...condition, vcenterId: 'x' } }))
    expect(live).toHaveTextContent('')
  })
})
