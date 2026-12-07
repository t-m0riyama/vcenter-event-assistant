import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useListLoad, type ListQuery } from './useListLoad'

/** 外から解決・失敗させられる Promise */
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

type Props = { query: ListQuery<string>; correct?: (data: string) => boolean }

function setup(initial: Props) {
  const shown: string[] = []
  const onData = vi.fn((data: string) => {
    if (currentProps.correct?.(data)) return true
    shown.push(data)
  })
  const onClear = vi.fn(() => shown.splice(0))
  const onStart = vi.fn()
  const onInvalid = vi.fn()
  let currentProps = initial
  const hook = renderHook((props: Props) => {
    currentProps = props
    return useListLoad(props.query, { onData, onClear, onStart, onInvalid })
  }, { initialProps: initial })
  return { ...hook, shown, onData, onClear, onStart, onInvalid }
}

describe('useListLoad', () => {
  it('最初は読み込み中で、取得できたら ready にしてデータを渡す', async () => {
    const d = deferred<string>()
    const { result, shown, onStart } = setup({ query: { key: 'a', fetch: () => d.promise } })
    expect(result.current.status).toBe('loading')
    expect(onStart).toHaveBeenCalledTimes(1)
    await act(async () => d.resolve('A'))
    expect(result.current.status).toBe('ready')
    expect(result.current.fetchedAt).not.toBeNull()
    expect(shown).toEqual(['A'])
  })

  it('遅れて届いた古い条件の応答は捨てる', async () => {
    const a = deferred<string>()
    const b = deferred<string>()
    const { result, rerender, shown } = setup({ query: { key: 'a', fetch: () => a.promise } })
    rerender({ query: { key: 'b', fetch: () => b.promise } })
    await act(async () => b.resolve('B'))
    await act(async () => a.resolve('A'))
    expect(shown).toEqual(['B'])
    expect(result.current.status).toBe('ready')
  })

  it('失敗したら理由を持ち、別の条件の一覧は消す（同じ条件の一覧は残す）', async () => {
    let next = deferred<string>()
    const query = { key: 'a', fetch: () => next.promise }
    const { result, rerender, shown, onClear } = setup({ query })
    await act(async () => next.resolve('A'))

    // 同じ条件の自動更新が失敗: 一覧と取得時刻を残す
    next = deferred<string>()
    const refresh = result.current.load({ background: true })
    await act(async () => {
      next.reject(new Error('down'))
      await refresh
    })
    expect(result.current.status).toBe('error')
    expect(result.current.listError).toContain('down')
    expect(onClear).not.toHaveBeenCalled()
    expect(shown).toEqual(['A'])
    expect(result.current.fetchedAt).not.toBeNull()

    // 別の条件の取得が失敗: 前の一覧を消す
    const b = deferred<string>()
    rerender({ query: { key: 'b', fetch: () => b.promise } })
    await act(async () => b.reject(new Error('down')))
    expect(onClear).toHaveBeenCalled()
    expect(shown).toEqual([])
    expect(result.current.fetchedAt).toBeNull()
  })

  it('入力が誤っているときは取得せず invalid にし、一覧を消す', async () => {
    const a = deferred<string>()
    const { result, rerender, onInvalid, onClear } = setup({ query: { key: 'a', fetch: () => a.promise } })
    rerender({ query: { invalid: true } })
    expect(result.current.status).toBe('invalid')
    expect(onInvalid).toHaveBeenCalledTimes(1)
    expect(onClear).toHaveBeenCalled()
    // 誤りの前に始めた取得の応答は捨てる
    await act(async () => a.resolve('A'))
    expect(result.current.status).toBe('invalid')
  })

  it('null の間は取得せず、状態も変えない', async () => {
    const fetch = vi.fn(() => Promise.resolve('A'))
    const { result, rerender } = setup({ query: { key: 'a', fetch } })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    rerender({ query: null })
    expect(result.current.status).toBe('ready')
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  // PR #520 で Codex が見つけた 3 つの競合
  it('自動更新は、同じ条件の進行中の取得を追い越さずにその結果を待つ', async () => {
    const first = deferred<string>()
    const fetch = vi.fn(() => first.promise)
    const { result, shown } = setup({ query: { key: 'a', fetch } })
    let refresh!: Promise<void>
    act(() => {
      refresh = result.current.load({ background: true })
    })
    expect(fetch).toHaveBeenCalledTimes(1)
    await act(async () => {
      first.resolve('A')
      await refresh
    })
    expect(shown).toEqual(['A'])
    expect(result.current.status).toBe('ready')
  })

  it('再試行の応答を待つ間に条件を変えたら「再試行中」を解く', async () => {
    const a = deferred<string>()
    const { result, rerender } = setup({ query: { key: 'a', fetch: () => a.promise } })
    await act(async () => a.reject(new Error('down')))
    expect(result.current.status).toBe('error')

    const retried = deferred<string>()
    rerender({ query: { key: 'a', fetch: () => retried.promise } })
    act(() => {
      void result.current.retry()
    })
    expect(result.current.retrying).toBe(true)

    const b = deferred<string>()
    rerender({ query: { key: 'b', fetch: () => b.promise } })
    await waitFor(() => expect(result.current.retrying).toBe(false))
    await act(async () => b.reject(new Error('down again')))
    expect(result.current.status).toBe('error')
    expect(result.current.retrying).toBe(false)
  })

  it('再試行の応答でページを補正したら、補正したページの取得まで「再試行中」を引き継ぐ', async () => {
    const a = deferred<string>()
    const { result, rerender } = setup({
      query: { key: 'page3', fetch: () => a.promise },
      correct: (data) => data === 'out of range',
    })
    await act(async () => a.reject(new Error('down')))

    const retried = deferred<string>()
    rerender({ query: { key: 'page3', fetch: () => retried.promise }, correct: (data) => data === 'out of range' })
    act(() => {
      void result.current.retry()
    })
    await act(async () => retried.resolve('out of range'))
    // 補正したので読み込み中のまま、再試行も続く
    expect(result.current.status).toBe('loading')
    expect(result.current.retrying).toBe(true)

    const corrected = deferred<string>()
    rerender({ query: { key: 'page2', fetch: () => corrected.promise } })
    expect(result.current.retrying).toBe(true)
    await act(async () => corrected.resolve('P2'))
    expect(result.current.status).toBe('ready')
    expect(result.current.retrying).toBe(false)
  })

  it('タブを開き直したとき、失敗したままのときだけ取り直す', async () => {
    let next = deferred<string>()
    const fetch = vi.fn(() => next.promise)
    const { result } = setup({ query: { key: 'a', fetch } })
    await act(async () => next.resolve('A'))
    act(() => result.current.reloadIfFailed())
    expect(fetch).toHaveBeenCalledTimes(1)

    next = deferred<string>()
    const refresh = result.current.load({ background: true })
    await act(async () => {
      next.reject(new Error('down'))
      await refresh
    })
    next = deferred<string>()
    act(() => result.current.reloadIfFailed())
    expect(fetch).toHaveBeenCalledTimes(3)
    await act(async () => next.resolve('A2'))
    expect(result.current.status).toBe('ready')
  })
})
