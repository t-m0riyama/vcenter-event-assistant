/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetNewAlertCountForTests } from '../../alerts/newAlertCount'
import { readDesktopNotificationEnabled, writeDesktopNotificationEnabled } from '../../alerts/newAlertNotice'
import { DesktopNotificationSetting } from './DesktopNotificationSetting'

class FakeNotification {
  static permission: NotificationPermission = 'default'
  static requestPermission = vi.fn(async (): Promise<NotificationPermission> => FakeNotification.permission)
}

beforeEach(() => {
  localStorage.clear()
  resetNewAlertCountForTests({ user: 'user:u1', session: 'session:u1:s1' })
  FakeNotification.permission = 'default'
  FakeNotification.requestPermission.mockReset()
  FakeNotification.requestPermission.mockImplementation(async () => FakeNotification.permission)
  vi.stubGlobal('Notification', FakeNotification)
  vi.stubGlobal('isSecureContext', true)
})
afterEach(() => {
  vi.unstubAllGlobals()
  resetNewAlertCountForTests(null)
})

const checkbox = () => screen.getByRole('checkbox', { name: '新しいアラートをデスクトップに通知する' })

describe('デスクトップ通知の設定', () => {
  it('既定は無効で、開いただけでは許可を求めない', () => {
    render(<DesktopNotificationSetting />)
    expect(checkbox()).not.toBeChecked()
    expect(checkbox()).not.toHaveAttribute('aria-label')
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled()
    expect(screen.getByText(/ブラウザの許可: まだ決めていません/)).toBeInTheDocument()
  })

  it('有効にした操作で許可を求め、許可されたら有効で保存する', async () => {
    FakeNotification.requestPermission.mockImplementation(async () => {
      FakeNotification.permission = 'granted'
      return 'granted'
    })
    render(<DesktopNotificationSetting />)
    fireEvent.click(checkbox())
    await waitFor(() => expect(checkbox()).toBeChecked())
    expect(FakeNotification.requestPermission).toHaveBeenCalledTimes(1)
    expect(readDesktopNotificationEnabled()).toBe(true)
    expect(screen.getByText(/ブラウザの許可: 許可されています/)).toBeInTheDocument()
  })

  it('許可を拒まれたら無効のままにし、理由を出す', async () => {
    FakeNotification.requestPermission.mockImplementation(async () => {
      FakeNotification.permission = 'denied'
      return 'denied'
    })
    render(<DesktopNotificationSetting />)
    fireEvent.click(checkbox())
    await waitFor(() => expect(screen.getByText(/ブラウザの許可: 拒否されています/)).toBeInTheDocument())
    expect(checkbox()).not.toBeChecked()
    expect(readDesktopNotificationEnabled()).toBe(false)
  })

  it('有効のまま許可を取り消されたら、チェックを外して表示し、ページに戻ったときにも読み直す', () => {
    writeDesktopNotificationEnabled(true)
    FakeNotification.permission = 'granted'
    render(<DesktopNotificationSetting />)
    expect(checkbox()).toBeChecked()
    FakeNotification.permission = 'denied'
    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    expect(checkbox()).not.toBeChecked()
    expect(screen.getByText(/ブラウザの許可: 拒否されています/)).toBeInTheDocument()
  })

  it('安全でないページ（HTTP）では操作できず、HTTPS で開く必要があると出す', () => {
    vi.stubGlobal('isSecureContext', false)
    writeDesktopNotificationEnabled(true)
    render(<DesktopNotificationSetting />)
    expect(checkbox()).toBeDisabled()
    expect(checkbox()).not.toBeChecked()
    expect(screen.getByText(/HTTPS（または localhost）で開く必要があります/)).toBeInTheDocument()
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled()
  })

  it('Notification が無いブラウザでは操作できず、理由を出す', () => {
    vi.stubGlobal('Notification', undefined)
    render(<DesktopNotificationSetting />)
    expect(checkbox()).toBeDisabled()
    expect(screen.getByText(/このブラウザはデスクトップ通知に対応していません/)).toBeInTheDocument()
  })

  it('無効にするときは許可を求めない', async () => {
    writeDesktopNotificationEnabled(true)
    FakeNotification.permission = 'granted'
    render(<DesktopNotificationSetting />)
    fireEvent.click(checkbox())
    await waitFor(() => expect(checkbox()).not.toBeChecked())
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled()
    expect(readDesktopNotificationEnabled()).toBe(false)
  })
})
