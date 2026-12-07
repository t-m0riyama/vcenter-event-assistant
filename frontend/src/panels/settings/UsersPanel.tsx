import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { apiDelete, apiGet, apiPatch, apiPost } from '../../api'
import { managedUserListSchema, type ManagedUser, type Role } from '../../api/schemas'
import { ROLE_LABELS } from '../../auth/roles'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useFieldErrors, type FieldErrors } from '../../hooks/useFieldErrors'
import { toErrorMessage } from '../../utils/errors'
import './UsersPanel.css'

const ROLES: readonly Role[] = ['viewer', 'operator', 'admin']

type CreateForm = {
  username: string
  display_name: string
  email: string
  role: Role
  password: string
  confirm: string
}

const CREATE_FIELDS = ['username', 'email', 'password', 'confirm'] as const
type CreateField = (typeof CREATE_FIELDS)[number]
const RESET_FIELDS = ['password', 'confirm'] as const
type ResetField = (typeof RESET_FIELDS)[number]

const PASSWORD_MISMATCH = 'パスワードが一致しません。'
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+$/

/** 作成の入力の理由（欄の直下に出す）。パスワードの長さはサーバーの設定で決まるので、サーバーの応答で知らせる */
function validateCreateForm(form: CreateForm): FieldErrors<CreateField> {
  const errors: FieldErrors<CreateField> = {}
  if (form.username.trim() === '') errors.username = 'ユーザー名を入力してください。'
  if (form.email.trim() !== '' && !EMAIL_PATTERN.test(form.email.trim())) errors.email = 'メールアドレスの形式で入力してください（例: user@example.com）。'
  if (form.password === '') errors.password = '初期パスワードを入力してください。'
  else if (form.confirm === '') errors.confirm = '確認のため、初期パスワードをもう一度入力してください。'
  else if (form.password !== form.confirm) errors.confirm = PASSWORD_MISMATCH
  return errors
}

function validateResetForm(form: PasswordForm): FieldErrors<ResetField> {
  const errors: FieldErrors<ResetField> = {}
  if (form.password === '') errors.password = '新しいパスワードを入力してください。'
  else if (form.confirm === '') errors.confirm = '確認のため、新しいパスワードをもう一度入力してください。'
  else if (form.password !== form.confirm) errors.confirm = PASSWORD_MISMATCH
  return errors
}

const EMPTY_CREATE: CreateForm = {
  username: '',
  display_name: '',
  email: '',
  role: 'viewer',
  password: '',
  confirm: '',
}

type EditForm = {
  display_name: string
  email: string
  role: Role
  is_active: boolean
}

type PasswordForm = { password: string; confirm: string }

function optionalText(value: string): string | null {
  const trimmed = value.trim()
  return trimmed === '' ? null : trimmed
}

/** ``principal_id``（利用者 ID:セッション ID）から利用者 ID を取り出す。 */
function principalUserId(principalId: string | null | undefined): string | null {
  return principalId ? principalId.split(':')[0] : null
}

/** ユーザー管理パネル（admin のみ）。ローカルユーザーの作成と、全ユーザーのロール・有効状態の管理。 */
export function UsersPanel({
  onError,
  active = true,
}: {
  onError: (e: string | null) => void
  /** サブタブが表示中か。開き直すたびに一覧を読み直す（ほかの管理者の変更やログインを反映するため）。 */
  active?: boolean
}) {
  const { me, refresh } = useAuth()
  const { timeZone } = useTimeZone()
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  const selfId = principalUserId(me.principal_id)
  /** ログイン中の自分か。principal_id を返さない古いサーバでは、認証先とユーザー名で見分ける。 */
  const isSelfUser = (u: ManagedUser): boolean =>
    selfId ? u.id === selfId : u.realm === me.realm && u.username === me.username
  const [list, setList] = useState<ManagedUser[]>([])
  const [form, setForm] = useState<CreateForm>(EMPTY_CREATE)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editForm, setEditForm] = useState<EditForm>({
    display_name: '',
    email: '',
    role: 'viewer',
    is_active: true,
  })
  // 編集を始めた時点の値。一覧を読み直しても変えず、これと比べて変えた項目だけを送る
  const [editOriginal, setEditOriginal] = useState<EditForm | null>(null)
  const [passwordFor, setPasswordFor] = useState<string | null>(null)
  const [passwordForm, setPasswordForm] = useState<PasswordForm>({ password: '', confirm: '' })
  const [notice, setNotice] = useState<string | null>(null)

  // 一覧の読み込みと操作の通し番号。後から届いた古い読み込みの結果で、操作後の一覧や
  // 新しいエラー表示を上書きしないため、最新のものだけを反映する
  const sequenceRef = useRef(0)
  // 操作の実行中か。実行中は画面の操作を止め、自動の読み直しもしない（操作のエラー表示を、
  // その後に始まった読み込みの成功で消さないため。操作が同時に重なることも防ぐ）
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)

  const load = useCallback(async () => {
    const sequence = ++sequenceRef.current
    try {
      const data = await apiGet<unknown>('/api/auth/users')
      if (sequence !== sequenceRef.current) return
      setList(managedUserListSchema.parse(data))
      // 前の読み込みの失敗表示を消す（タブを開き直しての再試行が成功した場合も）
      onError(null)
    } catch (e) {
      if (sequence !== sequenceRef.current) return
      onError(toErrorMessage(e))
    }
  }, [onError])

  useEffect(() => {
    if (!active || busyRef.current) return
    void load()
  }, [active, load])

  /** 操作を実行し、成功したら一覧を読み直してお知らせを出す。 */
  const run = async (action: () => Promise<unknown>, done: string): Promise<boolean> => {
    // 実行中の読み込みの結果は捨てる（操作前の一覧で上書きしたり、操作のエラーを消したりしないため）
    sequenceRef.current += 1
    busyRef.current = true
    setBusy(true)
    onError(null)
    setNotice(null)
    try {
      await action()
      setNotice(done)
      await load()
      return true
    } catch (e) {
      onError(toErrorMessage(e))
      return false
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const createErrors = useFieldErrors(CREATE_FIELDS)
  const createMismatch = form.confirm !== '' && form.password !== form.confirm
  const setCreateField = <K extends keyof CreateForm>(field: K, value: CreateForm[K]) => {
    setForm((current) => ({ ...current, [field]: value }))
    if (CREATE_FIELDS.some((f) => f === field)) createErrors.clear(field as CreateField)
    // 不一致はどちらの欄を直しても解けうるので、パスワードを変えたら確認欄の理由も消す
    if (field === 'password') createErrors.clear('confirm')
  }
  /** 確認欄は、入力中に不一致が分かった時点でも理由を出す */
  const createConfirmMessage = createErrors.errors.confirm ?? (createMismatch ? PASSWORD_MISMATCH : undefined)

  const create = async () => {
    if (createErrors.show(validateCreateForm(form))) return
    const ok = await run(
      () =>
        apiPost('/api/auth/users', {
          username: form.username.trim(),
          display_name: optionalText(form.display_name),
          email: optionalText(form.email),
          role: form.role,
          password: form.password,
        }),
      `ユーザー ${form.username.trim()} を作成しました。`,
    )
    if (ok) {
      setForm(EMPTY_CREATE)
      createErrors.reset()
    }
  }

  const startEdit = (u: ManagedUser) => {
    setPasswordFor(null)
    const original: EditForm = {
      display_name: u.display_name ?? '',
      email: u.email ?? '',
      role: u.role,
      is_active: u.is_active,
    }
    setEditingId(u.id)
    setEditOriginal(original)
    setEditForm(original)
  }

  const saveEdit = async (u: ManagedUser) => {
    if (!editOriginal) return
    // 編集を始めた時点から変えた項目だけを送る（別の管理者が同時に変えたほかの項目を、
    // 編集開始時の値で上書きしないため。途中で一覧を読み直しても基準は変えない）
    const body: Record<string, unknown> = {}
    const displayName = optionalText(editForm.display_name)
    const email = optionalText(editForm.email)
    if (displayName !== optionalText(editOriginal.display_name)) body.display_name = displayName
    if (email !== optionalText(editOriginal.email)) body.email = email
    const roleChanged = editForm.role !== editOriginal.role
    const activeChanged = editForm.is_active !== editOriginal.is_active
    if (roleChanged) body.role = editForm.role
    if (activeChanged) body.is_active = editForm.is_active
    if (Object.keys(body).length === 0) {
      setEditingId(null)
      return
    }
    if (roleChanged || activeChanged) {
      const self = isSelfUser(u)
      const ok = await confirm({
        title: 'ロール・有効の変更',
        message: (
          <>
            <p>{self ? 'あなた自身' : `ユーザー「${u.username}」`}のロールまたは有効の変更を保存しますか？</p>
            <p>
              保存すると、{self ? 'この画面を含むあなた自身のログイン' : `${u.username} のログイン`}はすべて解除されます。
              {self && 'もう一度ログインが必要です。'}
            </p>
          </>
        ),
        confirmLabel: '保存する',
      })
      if (!ok) return
    }
    const ok = await run(() => apiPatch(`/api/auth/users/${u.id}`, body), `${u.username} を更新しました。`)
    if (!ok) return
    setEditingId(null)
    if (isSelfUser(u)) {
      // ヘッダーのユーザーメニュー（表示名など）にも反映する。読み直せなくても更新自体は済んでいる
      await refresh().catch(() => {})
    }
  }

  const startPasswordReset = (u: ManagedUser) => {
    setEditingId(null)
    setPasswordFor(u.id)
    setPasswordForm({ password: '', confirm: '' })
    resetErrors.reset()
  }

  const resetErrors = useFieldErrors(RESET_FIELDS)
  const resetMismatch = passwordForm.confirm !== '' && passwordForm.password !== passwordForm.confirm
  const setResetField = (field: ResetField, value: string) => {
    setPasswordForm((current) => ({ ...current, [field]: value }))
    resetErrors.clear(field)
    if (field === 'password') resetErrors.clear('confirm')
  }
  const resetConfirmMessage = resetErrors.errors.confirm ?? (resetMismatch ? PASSWORD_MISMATCH : undefined)

  const resetPassword = async (u: ManagedUser) => {
    if (resetErrors.show(validateResetForm(passwordForm))) return
    const ok = await run(
      () => apiPost(`/api/auth/users/${u.id}/password`, { password: passwordForm.password }),
      `${u.username} のパスワードを再設定しました（ロックも解除し、ほかのログインは解除しました）。`,
    )
    if (ok) setPasswordFor(null)
  }

  const unlock = (u: ManagedUser) =>
    void run(() => apiPost(`/api/auth/users/${u.id}/unlock`, {}), `${u.username} のロックを解除しました。`)

  const revokeSessions = async (u: ManagedUser) => {
    const ok = await confirm({
      title: 'ログインの解除',
      message: isSelfUser(u) ? (
        <p>この画面以外のあなたのログインをすべて解除しますか？ この画面のログインは続きます。</p>
      ) : (
        <p>ユーザー「{u.username}」のログインをすべて解除しますか？ 次に使うときは、もう一度ログインが必要です。</p>
      ),
      confirmLabel: 'ログインを解除する',
    })
    if (!ok) return
    void run(() => apiPost(`/api/auth/users/${u.id}/sessions/revoke`, {}), `${u.username} のログインを解除しました。`)
  }

  const remove = async (u: ManagedUser) => {
    const ok = await confirm({
      title: 'ユーザーの削除',
      message: (
        <>
          <p>ユーザー「{u.username}」を削除しますか？</p>
          <p>ログイン中のセッションも終了します。この操作は元に戻せません。</p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    void run(() => apiDelete(`/api/auth/users/${u.id}`), `${u.username} を削除しました。`)
  }

  return (
    <div className="panel users-panel">
      <fieldset className="users-panel__fieldset" disabled={busy} aria-busy={busy}>
      <p className="hint">
        ログインできるユーザーを管理します。ロールの変更、無効化、またはパスワードの再設定を行うと、そのユーザーのログイン中のセッションは終了します。最後の有効な管理者は、降格・無効化・削除できません。
      </p>
      {notice && (
        <p className="users-panel__notice" role="status">
          {notice}
        </p>
      )}

      <h2>ローカルユーザーの作成</h2>
      <form
        className="form-grid users-panel__form"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          void create()
        }}
      >
        <div className="form-grid__field">
          <label>
            ユーザー名
            <input
              {...createErrors.fieldProps('username')}
              value={form.username}
              autoComplete="off"
              onChange={(e) => setCreateField('username', e.target.value)}
            />
          </label>
          {createErrors.fieldError('username')}
        </div>
        <label>
          表示名（任意）
          <input value={form.display_name} onChange={(e) => setCreateField('display_name', e.target.value)} />
        </label>
        <div className="form-grid__field">
          <label>
            メールアドレス（任意）
            <input
              {...createErrors.fieldProps('email')}
              type="email"
              value={form.email}
              onChange={(e) => setCreateField('email', e.target.value)}
            />
          </label>
          {createErrors.fieldError('email')}
        </div>
        <label>
          ロール
          <select value={form.role} onChange={(e) => setCreateField('role', e.target.value as Role)}>
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {ROLE_LABELS[r]}
              </option>
            ))}
          </select>
        </label>
        <div className="form-grid__field">
          <label>
            初期パスワード
            <input
              {...createErrors.fieldProps('password')}
              type="password"
              autoComplete="new-password"
              value={form.password}
              onChange={(e) => setCreateField('password', e.target.value)}
            />
          </label>
          {createErrors.fieldError('password')}
        </div>
        <div className="form-grid__field">
          <label>
            初期パスワード（確認）
            <input
              {...createErrors.fieldProps('confirm', createConfirmMessage)}
              type="password"
              autoComplete="new-password"
              value={form.confirm}
              onChange={(e) => setCreateField('confirm', e.target.value)}
            />
          </label>
          {createErrors.fieldError('confirm', createConfirmMessage)}
        </div>
        <div>
          <button type="submit" className="btn btn--filled">
            作成
          </button>
        </div>
      </form>

      <div className="users-panel__list-header">
        <h2>一覧</h2>
        <button
          type="button"
          className="btn btn--gray"
          onClick={() => {
            onError(null)
            void load()
          }}
        >
          再読み込み
        </button>
      </div>
      <table className="table users-panel__table">
        <thead>
          <tr>
            <th>ユーザー</th>
            <th>認証先</th>
            <th>ロール</th>
            <th>状態</th>
            <th>最終ログイン</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {list.map((u) => {
            const isSelf = isSelfUser(u)
            return (
              <Fragment key={u.id}>
                {editingId === u.id ? (
                  <tr>
                    <td>
                      <div className="users-panel__name">{u.username}</div>
                      <input
                        aria-label={`${u.username} の表示名`}
                        placeholder="表示名"
                        value={editForm.display_name}
                        onChange={(e) => setEditForm({ ...editForm, display_name: e.target.value })}
                      />
                      <input
                        type="email"
                        aria-label={`${u.username} のメールアドレス`}
                        placeholder="メールアドレス"
                        value={editForm.email}
                        onChange={(e) => setEditForm({ ...editForm, email: e.target.value })}
                      />
                    </td>
                    <td>{u.is_local ? 'ローカル' : 'ディレクトリ'}</td>
                    <td>
                      <select
                        aria-label={`${u.username} のロール`}
                        value={editForm.role}
                        disabled={!u.is_local}
                        title={u.is_local ? undefined : 'ディレクトリのユーザーのロールはグループの対応表で決まります'}
                        onChange={(e) => setEditForm({ ...editForm, role: e.target.value as Role })}
                      >
                        {ROLES.map((r) => (
                          <option key={r} value={r}>
                            {ROLE_LABELS[r]}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={editForm.is_active}
                          onChange={(e) => setEditForm({ ...editForm, is_active: e.target.checked })}
                        />
                        有効
                      </label>
                    </td>
                    <td>{u.last_login_at ? formatIsoInTimeZone(u.last_login_at, timeZone) : '—'}</td>
                    <td className="actions">
                      <button type="button" className="btn btn--filled" onClick={() => void saveEdit(u)}>
                        保存
                      </button>
                      <button type="button" className="btn btn--gray" onClick={() => setEditingId(null)}>
                        キャンセル
                      </button>
                    </td>
                  </tr>
                ) : (
                  <tr>
                    <td>
                      <div className="users-panel__name">
                        {u.username}
                        {isSelf && <span className="users-panel__self">（あなた）</span>}
                      </div>
                      {u.display_name && <div className="users-panel__sub">{u.display_name}</div>}
                      {u.email && <div className="users-panel__sub">{u.email}</div>}
                    </td>
                    <td>{u.is_local ? 'ローカル' : 'ディレクトリ'}</td>
                    <td>{ROLE_LABELS[u.role]}</td>
                    <td>
                      <span className="users-panel__badges">
                        {u.is_active ? (
                          <span className="badge badge--info">有効</span>
                        ) : (
                          <span className="badge">無効</span>
                        )}
                        {u.locked && <span className="badge badge--warning">ロック中</span>}
                      </span>
                    </td>
                    <td>{u.last_login_at ? formatIsoInTimeZone(u.last_login_at, timeZone) : '—'}</td>
                    <td className="actions">
                      <button type="button" className="btn btn--gray" onClick={() => startEdit(u)}>
                        編集
                      </button>
                      {u.is_local && (
                        <button type="button" className="btn btn--gray" onClick={() => startPasswordReset(u)}>
                          パスワード再設定
                        </button>
                      )}
                      {u.locked && (
                        <button type="button" className="btn btn--gray" onClick={() => unlock(u)}>
                          ロック解除
                        </button>
                      )}
                      <button type="button" className="btn btn--gray" onClick={() => void revokeSessions(u)}>
                        ログイン解除
                      </button>
                      {/* ディレクトリのユーザーは消しても次のログインで作り直されるので、無効化で止める */}
                      {!isSelf && u.is_local && (
                        <button type="button" className="btn btn--danger" onClick={() => void remove(u)}>
                          削除
                        </button>
                      )}
                    </td>
                  </tr>
                )}
                {passwordFor === u.id && (
                  <tr className="users-panel__password-row">
                    <td colSpan={6}>
                      <form
                        className="users-panel__password-form"
                        noValidate
                        onSubmit={(e) => {
                          e.preventDefault()
                          void resetPassword(u)
                        }}
                      >
                        <div className="form-grid__field">
                          <label>
                            {u.username} の新しいパスワード
                            <input
                              {...resetErrors.fieldProps('password')}
                              type="password"
                              autoComplete="new-password"
                              value={passwordForm.password}
                              onChange={(e) => setResetField('password', e.target.value)}
                            />
                          </label>
                          {resetErrors.fieldError('password')}
                        </div>
                        <div className="form-grid__field">
                          <label>
                            {u.username} の新しいパスワード（確認）
                            <input
                              {...resetErrors.fieldProps('confirm', resetConfirmMessage)}
                              type="password"
                              autoComplete="new-password"
                              value={passwordForm.confirm}
                              onChange={(e) => setResetField('confirm', e.target.value)}
                            />
                          </label>
                          {resetErrors.fieldError('confirm', resetConfirmMessage)}
                        </div>
                        <div className="actions">
                          <button type="submit" className="btn btn--filled">
                            再設定
                          </button>
                          <button type="button" className="btn btn--gray" onClick={() => setPasswordFor(null)}>
                            キャンセル
                          </button>
                        </div>
                      </form>
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
      </fieldset>
      {confirmDialog}
    </div>
  )
}
