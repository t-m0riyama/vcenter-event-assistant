import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SearchResponse } from '../api/schemas'
import { searchAll } from '../api/search'
import { GlobalSearch } from './GlobalSearch'

vi.mock('../api/search', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/search')>()),
  searchAll: vi.fn(),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const INCIDENT = '33333333-3333-4333-8333-333333333333'

function response(query: string, over: Partial<SearchResponse> = {}): SearchResponse {
  return {
    query,
    entities: {
      items: [
        { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'vm-42', entity_type: 'VirtualMachine', name: `${query}-vm`, removed_at: null },
        { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'host-1', entity_type: 'HostSystem', name: `${query}-host`, removed_at: '2026-12-01T00:00:00Z' },
      ],
      total: 12,
    },
    event_types: { items: [{ event_type: 'HostConnectionLostEvent', description: 'ホストとの接続が切れた' }], total: 1 },
    incidents: { items: [{ id: INCIDENT, title: `${query} の障害`, status: 'open', updated_at: '2026-12-01T00:00:00Z' }], total: 1 },
    ...over,
  }
}

const EMPTY_GROUP = { items: [], total: 0 }

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function show() {
  const onNavigate = vi.fn()
  render(
    <>
      <input aria-label="ほかの欄" />
      <GlobalSearch onNavigate={onNavigate} />
    </>,
  )
  return { onNavigate, input: screen.getByRole('combobox', { name: '横断検索' }) }
}

async function typeAndWait(input: HTMLElement, value: string) {
  fireEvent.change(input, { target: { value } })
  return await screen.findByRole('listbox', { name: '検索結果' })
}

function activeOption(input: HTMLElement) {
  const id = input.getAttribute('aria-activedescendant')
  return id ? document.getElementById(id) : null
}

beforeEach(() => {
  vi.mocked(searchAll).mockReset()
  vi.mocked(searchAll).mockImplementation(async (q) => response(q))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('横断検索（Issue #552）', () => {
  it('2 文字以上で検索し、種類ごとの見出しの付いた候補を出す', async () => {
    const { input } = show()
    expect(input).toHaveAttribute('aria-expanded', 'false')
    expect(input).toHaveAttribute('aria-autocomplete', 'list')
    const listbox = await typeAndWait(input, 'db')
    expect(input).toHaveAttribute('aria-expanded', 'true')
    expect(input).toHaveAttribute('aria-controls', listbox.id)
    expect(vi.mocked(searchAll)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(searchAll).mock.calls[0][0]).toBe('db')
    const groups = within(listbox).getAllByRole('group')
    expect(groups.map((g) => g.getAttribute('aria-label') ?? document.getElementById(g.getAttribute('aria-labelledby')!)?.textContent))
      .toEqual([expect.stringContaining('対象'), expect.stringContaining('イベント種別'), expect.stringContaining('インシデント')])
    // 上限で切ったことを見出しで知らせる
    expect(groups[0]).toHaveAccessibleName(/12 件中 2 件/)
    const options = within(listbox).getAllByRole('option')
    expect(options).toHaveLength(4)
    expect(options[0]).toHaveTextContent('db-vm')
    expect(options[0]).toHaveTextContent('vc-a')
    expect(options[1]).toHaveTextContent('削除済み')
    expect(options[2]).toHaveTextContent('ホストとの接続が切れた')
    expect(screen.getByRole('status')).toHaveTextContent('4 件の候補')
  })

  it('前後の空白を除いて 1 文字以下なら問い合わせず、案内を出す', async () => {
    const { input } = show()
    fireEvent.change(input, { target: { value: ' d ' } })
    expect(await screen.findByText('2 文字以上入力してください')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('検索語が短すぎます（2 文字以上）')
    await act(async () => { await new Promise((r) => setTimeout(r, 400)) })
    expect(vi.mocked(searchAll)).not.toHaveBeenCalled()
  })

  it('打ち続けている間は問い合わせず、止まってから最後の語で 1 回だけ問い合わせる', async () => {
    const { input } = show()
    for (const value of ['d', 'db', 'db-', 'db-0']) fireEvent.change(input, { target: { value } })
    await screen.findByRole('listbox', { name: '検索結果' })
    expect(vi.mocked(searchAll)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(searchAll).mock.calls[0][0]).toBe('db-0')
  })

  it('先に出した問い合わせの応答が後から届いても、新しい語の結果を残す', async () => {
    const first = deferred<SearchResponse>()
    const second = deferred<SearchResponse>()
    vi.mocked(searchAll).mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise)
    const { input } = show()
    fireEvent.change(input, { target: { value: 'old' } })
    await waitFor(() => expect(vi.mocked(searchAll)).toHaveBeenCalledTimes(1))
    fireEvent.change(input, { target: { value: 'new' } })
    await waitFor(() => expect(vi.mocked(searchAll)).toHaveBeenCalledTimes(2))
    // 古い問い合わせは打ち切る
    expect(vi.mocked(searchAll).mock.calls[0][1]?.aborted).toBe(true)
    await act(async () => { second.resolve(response('new')) })
    await screen.findByRole('option', { name: /new-vm/ })
    await act(async () => { first.resolve(response('old')) })
    expect(screen.queryByRole('option', { name: /old-vm/ })).not.toBeInTheDocument()
    expect(screen.getByRole('option', { name: /new-vm/ })).toBeInTheDocument()
  })

  it('失敗したら知らせ、候補を出さない', async () => {
    vi.mocked(searchAll).mockRejectedValueOnce(new Error('boom'))
    const { input } = show()
    fireEvent.change(input, { target: { value: 'db' } })
    expect(await screen.findByText(/検索できませんでした/)).toBeInTheDocument()
    expect(screen.queryByRole('option')).not.toBeInTheDocument()
  })

  it('見つからなければそう知らせる', async () => {
    vi.mocked(searchAll).mockResolvedValueOnce(
      response('zz', { entities: EMPTY_GROUP, event_types: EMPTY_GROUP, incidents: EMPTY_GROUP }),
    )
    const { input } = show()
    fireEvent.change(input, { target: { value: 'zz' } })
    expect(await screen.findByText('「zz」に一致するものはありません')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('一致する候補はありません')
    expect(screen.queryByRole('option')).not.toBeInTheDocument()
  })

  describe('キーボード', () => {
    it('↓↑ で候補を移り（端で反対の端へ）、aria-activedescendant と aria-selected を合わせる', async () => {
      const { input } = show()
      input.focus()
      const listbox = await typeAndWait(input, 'db')
      const options = within(listbox).getAllByRole('option')
      expect(input).not.toHaveAttribute('aria-activedescendant')
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      expect(activeOption(input)).toBe(options[0])
      expect(options[0]).toHaveAttribute('aria-selected', 'true')
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      expect(activeOption(input)).toBe(options[1])
      expect(options[0]).toHaveAttribute('aria-selected', 'false')
      fireEvent.keyDown(input, { key: 'ArrowUp' })
      fireEvent.keyDown(input, { key: 'ArrowUp' })
      expect(activeOption(input)).toBe(options[3])
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      expect(activeOption(input)).toBe(options[0])
      // フォーカスは欄のまま
      expect(input).toHaveFocus()
    })

    it('Enter で対象を選ぶと、その対象で絞った直近 24 時間のタイムラインへ移る', async () => {
      const { input, onNavigate } = show()
      input.focus()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(onNavigate).toHaveBeenCalledTimes(1)
      const hash: string = onNavigate.mock.calls[0][0]
      expect(hash.startsWith('#/timeline?')).toBe(true)
      const params = new URLSearchParams(hash.split('?')[1])
      expect(params.get('vcenter_id')).toBe(VC)
      expect(params.get('entity_moid')).toBe('vm-42')
      expect(params.get('entity')).toBe('db-vm')
      expect(params.get('range')).toBe('24h')
      // 選んだら閉じて語を消し、欄からフォーカスを外す（移った先の見出しへ移すため）
      expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
      expect(input).toHaveValue('')
      expect(input).not.toHaveFocus()
    })

    it('候補を選んでいなければ Enter は先頭の候補を開く', async () => {
      const { input, onNavigate } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(onNavigate.mock.calls[0][0]).toMatch(/^#\/timeline\?/)
    })

    it('Shift+Enter で対象の詳細を開く。対象でない候補では Enter と同じ', async () => {
      const { input, onNavigate } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      fireEvent.keyDown(input, { key: 'Enter', shiftKey: true })
      expect(onNavigate).toHaveBeenLastCalledWith(`#/entity/${VC}/vm-42`)
      await typeAndWait(input, 'db')
      for (let i = 0; i < 3; i++) fireEvent.keyDown(input, { key: 'ArrowDown' })
      fireEvent.keyDown(input, { key: 'Enter', shiftKey: true })
      expect(onNavigate).toHaveBeenLastCalledWith('#/events?event_type=HostConnectionLostEvent&min_score=0')
    })

    it('インシデントの候補はインシデントの詳細へ移る', async () => {
      const { input, onNavigate } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'ArrowUp' })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(onNavigate).toHaveBeenLastCalledWith(`#/incidents/${INCIDENT}`)
    })

    it('文字の変換中の Enter では選ばない', async () => {
      const { input, onNavigate } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'Enter', isComposing: true })
      fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 })
      expect(onNavigate).not.toHaveBeenCalled()
    })

    it('Escape で候補を閉じ、もう一度で語を消す', async () => {
      const { input } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'Escape' })
      expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
      expect(input).toHaveAttribute('aria-expanded', 'false')
      expect(input).toHaveValue('db')
      fireEvent.keyDown(input, { key: 'Escape' })
      expect(input).toHaveValue('')
    })

    it('↓ で閉じた候補を開き直す', async () => {
      const { input } = show()
      await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'Escape' })
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      expect(screen.getByRole('listbox', { name: '検索結果' })).toBeInTheDocument()
    })
  })

  describe('マウス', () => {
    it('候補を押すと移る。選んでいる対象の詳細へのリンクを候補の外に置く', async () => {
      const { input, onNavigate } = show()
      const listbox = await typeAndWait(input, 'db')
      fireEvent.keyDown(input, { key: 'ArrowDown' })
      const detail = screen.getByRole('link', { name: 'db-vm の詳細を開く' })
      expect(listbox).not.toContainElement(detail)
      expect(detail).toHaveAttribute('href', `#/entity/${VC}/vm-42`)
      fireEvent.click(within(listbox).getAllByRole('option')[2])
      expect(onNavigate).toHaveBeenLastCalledWith('#/events?event_type=HostConnectionLostEvent&min_score=0')
    })

    it('Tab で欄の外へ移ると閉じる', async () => {
      const { input } = show()
      input.focus()
      await typeAndWait(input, 'db')
      const other = screen.getByRole('textbox', { name: 'ほかの欄' })
      fireEvent.blur(input, { relatedTarget: other })
      expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
      expect(input).not.toHaveAttribute('aria-controls')
    })

    it('外を押すと閉じる', async () => {
      const { input } = show()
      await typeAndWait(input, 'db')
      fireEvent.pointerDown(document.body)
      expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    })
  })

  describe('ショートカット', () => {
    it('/ で欄へ移る（ページの文字としては入れない）', () => {
      const { input } = show()
      const event = new KeyboardEvent('keydown', { key: '/', bubbles: true, cancelable: true })
      document.body.dispatchEvent(event)
      expect(input).toHaveFocus()
      expect(event.defaultPrevented).toBe(true)
    })

    it('ほかの欄に入力している間の / は奪わない', () => {
      const { input } = show()
      const other = screen.getByRole('textbox', { name: 'ほかの欄' })
      other.focus()
      const event = new KeyboardEvent('keydown', { key: '/', bubbles: true, cancelable: true })
      other.dispatchEvent(event)
      expect(other).toHaveFocus()
      expect(event.defaultPrevented).toBe(false)
      expect(input).not.toHaveFocus()
    })

    it('変換中・修飾キー付きの / は奪わない', () => {
      const { input } = show()
      for (const init of [{ isComposing: true }, { ctrlKey: true }, { metaKey: true }, { altKey: true }]) {
        const event = new KeyboardEvent('keydown', { key: '/', bubbles: true, cancelable: true, ...init })
        document.body.dispatchEvent(event)
        expect(event.defaultPrevented).toBe(false)
      }
      expect(input).not.toHaveFocus()
    })

    it('Ctrl+K と ⌘K は入力中でも欄へ移る', () => {
      const { input } = show()
      const other = screen.getByRole('textbox', { name: 'ほかの欄' })
      for (const init of [{ ctrlKey: true }, { metaKey: true }]) {
        other.focus()
        const event = new KeyboardEvent('keydown', { key: 'k', bubbles: true, cancelable: true, ...init })
        other.dispatchEvent(event)
        expect(input).toHaveFocus()
        expect(event.defaultPrevented).toBe(true)
      }
    })

    it('モーダルのダイアログを開いている間は、どちらのショートカットも効かない', () => {
      const { input } = show()
      const dialog = document.createElement('div')
      dialog.setAttribute('role', 'dialog')
      dialog.setAttribute('aria-modal', 'true')
      document.body.appendChild(dialog)
      try {
        for (const init of [{ key: '/' }, { key: 'k', ctrlKey: true }]) {
          const event = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })
          document.body.dispatchEvent(event)
          expect(event.defaultPrevented).toBe(false)
        }
        expect(input).not.toHaveFocus()
      } finally {
        dialog.remove()
      }
    })
  })

  it('狭い幅のための開くボタンを持ち、押すと欄へフォーカスを移す', () => {
    const { input } = show()
    const open = screen.getByRole('button', { name: '検索を開く' })
    expect(open).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(open)
    expect(open).toHaveAttribute('aria-expanded', 'true')
    expect(input).toHaveFocus()
    fireEvent.keyDown(input, { key: 'Escape' })
    // 語が無ければ 1 回で閉じて、開いたボタンへ戻す
    expect(open).toHaveAttribute('aria-expanded', 'false')
    expect(open).toHaveFocus()
  })
})
