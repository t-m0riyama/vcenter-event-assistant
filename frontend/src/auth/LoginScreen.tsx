import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { Me, Realm } from '../api/schemas'
import { login } from './authApi'
import { toErrorMessage } from '../utils/errors'

type Props = {
  readonly realms: readonly Realm[]
  /** セッション切れなど、ログイン画面に戻った理由。 */
  readonly notice?: string | null
  /** 最初に選んでおく認証先。一覧にない（無効にされた等）ときは先頭にする */
  readonly initialRealm?: string | null
  readonly onLoggedIn: (me: Me) => void
}

/** ログイン画面。認証先（realm）は 2 件以上あるときだけ選ばせる。 */
export function LoginScreen({ realms, notice, initialRealm, onLoggedIn }: Props) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [realm, setRealm] = useState(
    () => realms.find((r) => r.id === initialRealm)?.id ?? realms[0]?.id ?? 'local',
  )
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  /** 失敗の回数。同じ理由で続けて失敗しても、そのたびにパスワード欄へ戻すのに使う */
  const [failures, setFailures] = useState(0)
  const passwordRef = useRef<HTMLInputElement>(null)

  // 送信中は欄を無効にするのでフォーカスが body に落ちる。失敗したら、欄が有効に戻った後でパスワード欄へ戻す
  useEffect(() => {
    if (failures > 0 && !submitting) passwordRef.current?.focus()
  }, [failures, submitting])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      onLoggedIn(await login({ username: username.trim(), password, realm }))
    } catch (err) {
      setError(toErrorMessage(err))
      setPassword('')
      setFailures((n) => n + 1)
    } finally {
      setSubmitting(false)
    }
  }

  const noRealm = realms.length === 0

  return (
    <div className="login-screen">
      <form className="login-card panel" onSubmit={(e) => void submit(e)} aria-label="ログイン">
        <div className="login-card__brand">
          <img src="/favicon-small-light.svg" alt="" className="header__logo header__logo--light" width={44} height={44} />
          <img src="/favicon-small.svg" alt="" className="header__logo header__logo--dark" width={44} height={44} />
          <h1 className="login-card__title">vCenter Event Assistant</h1>
        </div>

        {notice && !error && (
          <p className="login-card__notice" role="status">
            {notice}
          </p>
        )}
        {error && (
          <div id="login-error" className="error-banner" role="alert">
            {error}
          </div>
        )}
        {noRealm && (
          <div className="error-banner" role="alert">
            ログインできる認証先がありません。管理者に連絡してください。
          </div>
        )}

        {realms.length > 1 && (
          <label className="login-card__field">
            認証先
            <select value={realm} onChange={(e) => setRealm(e.target.value)} disabled={submitting}>
              {realms.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="login-card__field">
          ユーザー名
          <input
            type="text"
            name="username"
            autoComplete="username"
            autoFocus
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            disabled={submitting || noRealm}
          />
        </label>
        <label className="login-card__field">
          パスワード
          <input
            ref={passwordRef}
            type="password"
            name="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={submitting || noRealm}
            // フォーカスを戻したときに、帯の読み上げが途切れてもエラー文が読まれるよう欄に結ぶ
            aria-describedby={error ? 'login-error' : undefined}
          />
        </label>
        <button
          type="submit"
          className="btn btn--filled login-card__submit"
          disabled={submitting || noRealm || username.trim() === '' || password === ''}
          aria-busy={submitting ? 'true' : 'false'}
        >
          {submitting ? 'ログイン中…' : 'ログイン'}
        </button>
      </form>
    </div>
  )
}
