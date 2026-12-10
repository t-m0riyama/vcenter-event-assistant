import { useEffect, useState } from 'react'
import {
  desktopNotificationState,
  readDesktopNotificationEnabled,
  requestDesktopNotificationPermission,
  writeDesktopNotificationEnabled,
  type DesktopNotificationState,
} from '../../alerts/newAlertNotice'

const STATE_TEXT: Record<DesktopNotificationState, string> = {
  unsupported: 'このブラウザはデスクトップ通知に対応していません。ページのタイトルの件数だけで知らせます。',
  insecure: 'デスクトップ通知を使うには、この画面を HTTPS（または localhost）で開く必要があります。ページのタイトルの件数だけで知らせます。',
  default: 'ブラウザの許可: まだ決めていません（有効にすると許可を求めます）。',
  granted: 'ブラウザの許可: 許可されています。',
  denied: 'ブラウザの許可: 拒否されています。通知を出すには、ブラウザのサイトの設定で通知を許可してください。',
}

/**
 * 新しいアラートのデスクトップ通知（Issue #556）の設定。既定は無効で、ログインした利用者ごとに保存する。
 * 許可は有効にする操作の中だけで求める。チェックは、実際に通知が出る状態（有効で、許可がある）を表す。
 * 許可の状態は、表示のたびとページに戻ったときに読み直す（ブラウザの設定で取り消されることがある）。
 */
export function DesktopNotificationSetting() {
  const [enabled, setEnabled] = useState(readDesktopNotificationEnabled)
  const [state, setState] = useState(desktopNotificationState)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const refresh = () => setState(desktopNotificationState())
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [])

  const change = async (next: boolean) => {
    if (!next) {
      writeDesktopNotificationEnabled(false)
      setEnabled(false)
      return
    }
    setBusy(true)
    try {
      const permission = desktopNotificationState() === 'granted' ? 'granted' : await requestDesktopNotificationPermission()
      setState(permission)
      const ok = permission === 'granted'
      writeDesktopNotificationEnabled(ok)
      setEnabled(ok)
    } finally {
      setBusy(false)
    }
  }

  const unavailable = state === 'unsupported' || state === 'insecure'
  return (
    <div className="general-settings-field">
      <p className="hint">
        画面を開いている間に新しく発火したアラートと新しい重大アラームの件数は、どのタブでもページのタイトルに出ます。有効にすると、デスクトップ通知でも知らせます（ブラウザの許可が要ります）。設定はこのブラウザに、ログインした利用者ごとに保存されます。
      </p>
      <label className="tz-select tz-select--inline">
        <input
          type="checkbox"
          checked={enabled && state === 'granted'}
          disabled={unavailable || busy}
          onChange={(e) => void change(e.target.checked)}
          aria-describedby="desktop-notification-state"
        />
        新しいアラートをデスクトップに通知する
      </label>
      <p className="hint" id="desktop-notification-state" role="status">
        {STATE_TEXT[state]}
      </p>
    </div>
  )
}
