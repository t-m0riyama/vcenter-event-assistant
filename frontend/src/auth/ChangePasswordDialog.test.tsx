/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MUTATION_NETWORK_ERROR_MESSAGE, onUnauthorized, setExpectedPrincipal } from '../api'
import { ChangePasswordDialog } from './ChangePasswordDialog'

function fill(current: string, next: string, confirm: string) {
  fireEvent.change(screen.getByLabelText('現在のパスワード'), { target: { value: current } })
  fireEvent.change(screen.getByLabelText('新しいパスワード'), { target: { value: next } })
  fireEvent.change(screen.getByLabelText('新しいパスワード（確認）'), { target: { value: confirm } })
}

describe('ChangePasswordDialog', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('確認欄が一致しなければ送信できない', () => {
    vi.stubGlobal('fetch', vi.fn())
    render(<ChangePasswordDialog onClose={() => {}} />)
    fill('old password', 'new long password', 'different')
    expect(screen.getByText('新しいパスワードが一致しません。')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '変更する' })).toBeDisabled()
  })

  it('変更に成功したら完了を表示し、入力欄を空にする', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response(null, { status: 204 })))
    vi.stubGlobal('fetch', fetchMock)
    render(<ChangePasswordDialog onClose={() => {}} />)
    fill('old password', 'new long password', 'new long password')
    fireEvent.click(screen.getByRole('button', { name: '変更する' }))
    expect(await screen.findByRole('status')).toHaveTextContent('パスワードを変更しました')
    expect(screen.getByLabelText('現在のパスワード')).toHaveValue('')
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/auth/me/password')
    expect(JSON.parse(String(init.body))).toEqual({
      current_password: 'old password',
      new_password: 'new long password',
    })
  })

  it('通信が切れたら、変わったかわからないと伝え、「時間をおいて再度」とは書かない', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))))
    render(<ChangePasswordDialog onClose={() => {}} />)
    fill('old password', 'new long password', 'new long password')
    fireEvent.click(screen.getByRole('button', { name: '変更する' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(MUTATION_NETWORK_ERROR_MESSAGE)
  })

  it('サーバの理由（400 の detail）を表示する', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(
          new Response(JSON.stringify({ detail: '現在のパスワードが正しくありません。' }), { status: 400 }),
        ),
      ),
    )
    render(<ChangePasswordDialog onClose={() => {}} />)
    fill('wrong', 'new long password', 'new long password')
    fireEvent.click(screen.getByRole('button', { name: '変更する' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('現在のパスワードが正しくありません。')
  })

  it('セッションが切れていたら（401）ログイン画面へ戻すよう通知する', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{"detail":"x"}', { status: 401 }))))
    const listener = vi.fn()
    const off = onUnauthorized(listener)
    try {
      render(<ChangePasswordDialog onClose={() => {}} />)
      fill('old password', 'new long password', 'new long password')
      fireEvent.click(screen.getByRole('button', { name: '変更する' }))
      expect(await screen.findByRole('alert')).toHaveTextContent('ログインの有効期限が切れました')
      expect(listener).toHaveBeenCalledTimes(1)
    } finally {
      off()
    }
  })

  it('表示中の利用者を送り、別の利用者に切り替わっていたら（409）その旨を表示する', async () => {
    const fetchMock = vi.fn(() =>
      Promise.resolve(
        new Response('{"detail":"x"}', { status: 409, headers: { 'X-VEA-Principal': 'id-bob:s1' } }),
      ),
    )
    vi.stubGlobal('fetch', fetchMock)
    setExpectedPrincipal('id-alice:s1')
    try {
      render(<ChangePasswordDialog onClose={() => {}} />)
      fill('old password', 'new long password', 'new long password')
      fireEvent.click(screen.getByRole('button', { name: '変更する' }))
      expect(await screen.findByRole('alert')).toHaveTextContent('別のタブで利用者が切り替わりました')
      const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
      expect(new Headers(init.headers).get('X-VEA-Expected-Principal')).toBe('id-alice:s1')
    } finally {
      setExpectedPrincipal(null)
    }
  })
})
