import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { z } from 'zod'
import { ApiError, apiDelete, apiGet, apiPatch, apiPost, formatValidationDetail, validationIssues } from '../../api'
import { getInventoryStatus } from '../../api/inventory'
import { vcenterSchema, type InventoryStatusResponse, type InventoryVCenterStatus, type VCenter } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { CollectionFailure, CurrentCollectionFailure } from '../../components/CollectionFailure'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useFieldErrors } from '../../hooks/useFieldErrors'
import { getCollectionFailureState } from '../../utils/collectionFailureState'
import { toErrorMessage } from '../../utils/errors'
import './VCentersPanel.css'

const vcenterListSchema = z.array(vcenterSchema)

/** 接続テストの結果。行の下に出す。 */
type ConnectionTestResult = { ok: true; message: string; recommendation: string | null } | { ok: false; message: string }

const connectionTestResponseSchema = z.object({
  product_name: z.string().optional(),
  product_version: z.string().optional(),
  recommend_ssl_verification: z.boolean().optional(),
  recommend_ssl_verification_message: z.string().optional(),
})

const SSL_RECOMMENDATION = '本番環境では SSL 証明書検証（verify_ssl）を有効にすることを推奨します。'

/** 接続テストの応答を、行の下に出す日本語の結果にする。 */
function connectionTestSuccess(response: unknown): ConnectionTestResult {
  const r = connectionTestResponseSchema.safeParse(response)
  const data = r.success ? r.data : {}
  const product = [data.product_name, data.product_version].filter((v) => v && v.trim()).join(' ')
  return {
    ok: true,
    message: product ? `接続できました（${product}）` : '接続できました',
    recommendation: data.recommend_ssl_verification ? (data.recommend_ssl_verification_message ?? SSL_RECOMMENDATION) : null,
  }
}

/**
 * 接続テストの失敗を、行の下に出す日本語の結果にする。
 * 接続の失敗（502）は画面の汎用の文言に置き換わるため、サーバが付けた理由をそのまま出す。
 */
function connectionTestFailure(e: unknown): ConnectionTestResult {
  if (e instanceof ApiError && e.errorCode === 'vcenter_connection_failed' && typeof e.detail === 'string' && e.detail.trim()) {
    return { ok: false, message: e.detail }
  }
  return { ok: false, message: `接続テストを実行できませんでした。${toErrorMessage(e)}` }
}
type VCenterProtocol = VCenter['protocol']
type VCenterFormState = {
  name: string
  host: string
  protocol: VCenterProtocol
  port: number
  username: string
  password: string
  verify_ssl: boolean
  is_enabled: boolean
}

type AddField = 'name' | 'host' | 'port' | 'username' | 'password'
type AddErrors = Partial<Record<AddField, string>>

/** 登録フォームの欄と、サーバの検証エラーの項目（loc）を対応付ける画面のラベル。 */
const ADD_FIELD_LABELS: Record<AddField, string> = {
  name: '表示名',
  host: 'ホスト',
  port: 'ポート',
  username: 'ユーザー',
  password: 'パスワード',
}
const ADD_FIELDS = Object.keys(ADD_FIELD_LABELS) as AddField[]
/** 欄の下に出さない項目も、上の帯では画面のラベルで示す。 */
const ADD_BANNER_LABELS: Readonly<Record<string, string>> = {
  ...ADD_FIELD_LABELS,
  protocol: 'プロトコル',
  verify_ssl: 'SSL 証明書の検証',
  is_enabled: '収集',
}

/** 送る前に確かめる（必須の 4 欄とポートの範囲）。値の形の細かい検証はサーバに任せる。 */
function validateVCenterAddForm(form: VCenterFormState): AddErrors {
  const errors: AddErrors = {}
  for (const field of ['name', 'host', 'username'] as const) {
    if (!form[field].trim()) errors[field] = `${ADD_FIELD_LABELS[field]}を入力してください。`
  }
  // パスワードは空白も文字として受け付ける（サーバと同じ）
  if (!form.password) errors.password = `${ADD_FIELD_LABELS.password}を入力してください。`
  if (!Number.isInteger(form.port) || form.port < 1 || form.port > 65535) {
    errors.port = 'ポートは 1〜65535 の整数で入力してください。'
  }
  return errors
}

/** vCenter 接続設定パネル。 */
export function VCentersPanel({ onError, active = true }: { onError: (e: string | null) => void; active?: boolean }) {
  const { hasRole } = useAuth()
  const { timeZone } = useTimeZone()
  // 登録・編集・削除は admin、接続テストは operator 以上（サーバの権限と同じ）
  const canEdit = hasRole('admin')
  const canTest = hasRole('operator')
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  const [list, setList] = useState<VCenter[] | null>(null)
  const [inventoryLoad, setInventoryLoad] = useState<{
    list: VCenter[]
    result: InventoryStatusResponse | 'error'
  } | null>(null)
  const inventory = inventoryLoad?.list === list ? inventoryLoad.result : null
  const inventoryById = new Map(inventory && inventory !== 'error'
    ? inventory.vcenters.map((status) => [status.vcenter_id, status])
    : [])
  const [form, setForm] = useState<VCenterFormState>({
    name: '',
    host: '',
    protocol: 'https',
    port: 443,
    username: '',
    password: '',
    verify_ssl: true,
    is_enabled: true,
  })

  const {
    fieldProps: addFieldProps,
    fieldError: addFieldError,
    clear: clearAddError,
    show: showAddErrors,
    reset: resetAddErrors,
  } = useFieldErrors(ADD_FIELDS)
  const setAddField = <K extends keyof VCenterFormState>(field: K, value: VCenterFormState[K]) => {
    setForm((current) => ({ ...current, [field]: value }))
    if (ADD_FIELDS.some((f) => f === field)) clearAddError(field as AddField)
  }

  // 編集中の vCenter ID（null なら編集モードでない）
  const [editingId, setEditingId] = useState<string | null>(null)
  /** 接続テストの実行中の vCenter（二重に押させない）と、行ごとの最後の結果。 */
  const [testingIds, setTestingIds] = useState<ReadonlySet<string>>(() => new Set())
  const testingRef = useRef(new Set<string>())
  /** vCenter ごとの設定の世代。保存で上げ、古い設定で始めたテストの結果を捨てる。 */
  const settingsGenRef = useRef(new Map<string, number>())
  const [testResults, setTestResults] = useState<Readonly<Record<string, ConnectionTestResult>>>({})

  // 編集フォームの値
  const [editForm, setEditForm] = useState<VCenterFormState>({
    name: '',
    host: '',
    protocol: 'https',
    port: 443,
    username: '',
    password: '',
    verify_ssl: true,
    is_enabled: true,
  })

  const load = useCallback(async () => {
    onError(null)
    try {
      const data = await apiGet<unknown>('/api/vcenters')
      setList(vcenterListSchema.parse(data))
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }, [onError])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount fetch
    void load()
  }, [load])

  useEffect(() => {
    // 一覧の読み込みが成功したときと、登録・編集・削除などで一覧を取り直したときに収集状態も更新する。
    if (!list) return
    let cancelled = false
    void getInventoryStatus().then(
      (status) => { if (!cancelled) setInventoryLoad({ list, result: status }) },
      () => { if (!cancelled) setInventoryLoad({ list, result: 'error' }) },
    )
    return () => { cancelled = true }
  }, [list])

  const add = async () => {
    onError(null)
    const errors = validateVCenterAddForm(form)
    if (Object.keys(errors).length > 0) {
      showAddErrors(errors)
      return
    }
    resetAddErrors()
    try {
      await apiPost('/api/vcenters', form)
      setForm({
        name: '',
        host: '',
        protocol: 'https',
        port: 443,
        username: '',
        password: '',
        verify_ssl: true,
        is_enabled: true,
      })
      await load()
    } catch (e) {
      // サーバの検証エラーは、対応する欄の下に出す。欄の無い項目は上のエラーの帯に出す
      const detail = e instanceof ApiError && e.status === 422 && Array.isArray(e.detail) ? e.detail : []
      const issues = validationIssues(detail)
      const fieldErrors: AddErrors = {}
      for (const issue of issues) {
        const field = ADD_FIELDS.find((f) => f === issue.field)
        if (field) fieldErrors[field] ??= issue.message
      }
      if (Object.keys(fieldErrors).length > 0) showAddErrors(fieldErrors)
      // 欄の無い項目は上の帯に出す（欄に出したものは除く）
      const others = detail.filter((entry) => !validationIssues([entry]).some(({ field }) => ADD_FIELDS.some((f) => f === field)))
      const banner = formatValidationDetail(others, ADD_BANNER_LABELS)
      if (issues.length === 0) onError(toErrorMessage(e))
      else if (banner) onError(banner)
    }
  }

  const remove = async (v: VCenter) => {
    const ok = await confirm({
      title: 'vCenter の削除',
      message: (
        <>
          <p>
            vCenter「{v.name}」（{v.host}）を削除しますか？
          </p>
          <p>
            この vCenter から集めたイベント・ログ・メトリクス・インベントリ・アラームの履歴と、イベントに書いた運用メモ、診断の設定の「実行の対象」も削除されます。インシデントに写した内容は残ります。この操作は元に戻せません。
          </p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    onError(null)
    try {
      await apiDelete(`/api/vcenters/${v.id}`)
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const toggleEnabled = async (v: VCenter) => {
    const ok = await confirm(
      v.is_enabled
        ? {
            title: 'vCenter を無効にする',
            message: (
              <>
                <p>vCenter「{v.name}」を無効にしますか？</p>
                <p>
                  イベント・ログ・メトリクス・インベントリ・アラームなどの定期的な収集を止めます。集めたデータは残り（保持期間を過ぎたものは通常どおり削除されます）、有効にすると収集を再開します。
                </p>
              </>
            ),
            confirmLabel: '無効にする',
          }
        : {
            title: 'vCenter を有効にする',
            message: (
              <>
                <p>vCenter「{v.name}」を有効にしますか？</p>
                <p>イベント・ログ・メトリクス・インベントリ・アラームなどの定期的な収集を再開します。</p>
              </>
            ),
            confirmLabel: '有効にする',
          },
    )
    if (!ok) return
    onError(null)
    try {
      await apiPatch(`/api/vcenters/${v.id}`, {
        is_enabled: !v.is_enabled,
      })
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const test = async (id: string) => {
    // 同じ描画の間に 2 回押されても 1 回だけ送る
    if (testingRef.current.has(id)) return
    testingRef.current.add(id)
    const gen = settingsGenRef.current.get(id) ?? 0
    setTestingIds((prev) => new Set(prev).add(id))
    setTestResults((prev) => {
      const next = { ...prev }
      delete next[id]
      return next
    })
    let result: ConnectionTestResult
    try {
      result = connectionTestSuccess(await apiGet<unknown>(`/api/vcenters/${id}/test`))
    } catch (e) {
      result = connectionTestFailure(e)
    }
    // テストの間に設定を保存していたら、その結果は今の設定のものではないので出さない
    if ((settingsGenRef.current.get(id) ?? 0) === gen) {
      setTestResults((prev) => ({ ...prev, [id]: result }))
    }
    testingRef.current.delete(id)
    setTestingIds((prev) => {
      const next = new Set(prev)
      next.delete(id)
      return next
    })
  }

  const startEdit = (v: VCenter) => {
    setEditingId(v.id)
    setEditForm({
      name: v.name,
      host: v.host,
      protocol: v.protocol,
      port: v.port,
      username: v.username,
      password: '', // パスワードは API レスポンスに含まれない
      verify_ssl: v.verify_ssl,
      is_enabled: v.is_enabled,
    })
  }

  const cancelEdit = () => {
    setEditingId(null)
  }

  const saveEdit = async () => {
    if (!editingId) return
    onError(null)
    try {
      // パスワードが空の場合はリクエストから除外（既存値を保持）
      const body: Record<string, unknown> = {
        name: editForm.name,
        host: editForm.host,
        protocol: editForm.protocol,
        port: editForm.port,
        username: editForm.username,
        verify_ssl: editForm.verify_ssl,
        is_enabled: editForm.is_enabled,
      }
      if (editForm.password) {
        body.password = editForm.password
      }
      await apiPatch(`/api/vcenters/${editingId}`, body)
      // 設定が変わったので、前の接続テストの結果（実行中のものも）は使えない
      const savedId = editingId
      settingsGenRef.current.set(savedId, (settingsGenRef.current.get(savedId) ?? 0) + 1)
      setTestResults((prev) => {
        const next = { ...prev }
        delete next[savedId]
        return next
      })
      setEditingId(null)
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  return (
    <div className="panel">
      <p className="hint">
        vCenter の接続先と認証情報をサーバーに保存します。パスワードは暗号化して保存されます。イベントの収集と接続確認の対象となるのは、有効にした接続のみです。
      </p>
      {canEdit && (
        <>
          <h2>登録</h2>
          <div className="form-grid">
            <div className="form-grid__field">
              <label>
                表示名
                <input
                  {...addFieldProps('name')}
                  required
                  value={form.name}
                  onChange={(e) => setAddField('name', e.target.value)}
                />
              </label>
              {addFieldError('name')}
            </div>
            <div className="form-grid__field">
              <label>
                ホスト
                <input
                  {...addFieldProps('host')}
                  required
                  value={form.host}
                  onChange={(e) => setAddField('host', e.target.value)}
                />
              </label>
              {addFieldError('host')}
            </div>
            <label>
              プロトコル
              <select
                value={form.protocol}
                onChange={(e) =>
                  setForm({
                    ...form,
                    protocol: e.target.value === 'http' ? 'http' : 'https',
                    verify_ssl: e.target.value === 'http' ? false : form.verify_ssl,
                  })
                }
              >
                <option value="https">HTTPS</option>
                <option value="http">HTTP</option>
              </select>
            </label>
            <div className="form-grid__field">
              <label>
                ポート
                <input
                  {...addFieldProps('port')}
                  type="number"
                  min={1}
                  max={65535}
                  required
                  value={form.port}
                  onChange={(e) => setAddField('port', Number(e.target.value))}
                />
              </label>
              {addFieldError('port')}
            </div>
            <div className="form-grid__field">
              <label>
                ユーザー
                <input
                  {...addFieldProps('username')}
                  required
                  value={form.username}
                  onChange={(e) => setAddField('username', e.target.value)}
                />
              </label>
              {addFieldError('username')}
            </div>
            <div className="form-grid__field">
              <label>
                パスワード
                <input
                  {...addFieldProps('password')}
                  type="password"
                  required
                  value={form.password}
                  onChange={(e) => setAddField('password', e.target.value)}
                />
              </label>
              {addFieldError('password')}
            </div>
            <label className="check">
              <input
                type="checkbox"
                checked={form.protocol === 'https' && form.verify_ssl}
                disabled={form.protocol !== 'https'}
                onChange={(e) => setForm({ ...form, verify_ssl: e.target.checked })}
              />
              SSL 証明書を検証（HTTPS のみ）
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={form.is_enabled}
                onChange={(e) => setForm({ ...form, is_enabled: e.target.checked })}
              />
              有効
            </label>
          </div>
          <button type="button" className="btn btn--filled" onClick={() => void add()}>
            追加
          </button>
        </>
      )}

      <h2>一覧</h2>
      {inventory === 'error' && <p className="hint" role="note">関係の収集状態を読み込めませんでした。</p>}
      {inventory && inventory !== 'error' && !inventory.enabled && <p className="hint" role="note">関係の収集は無効です。</p>}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>名前</th>
              <th>ホスト</th>
              <th>SSL 検証</th>
              <th>有効</th>
              <th>ユーザー</th>
              {!editingId && <th>収集の状態</th>}
              <th />
            </tr>
          </thead>
          <tbody>
            {list?.map((v) =>
              editingId === v.id ? (
                <tr key={v.id}>
                  <td>
                    <input
                      value={editForm.name}
                      onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
                      aria-label="表示名"
                    />
                  </td>
                  <td>
                    <div className="vcenter-endpoint-edit">
                      <select
                        value={editForm.protocol}
                        onChange={(e) =>
                          setEditForm({
                            ...editForm,
                            protocol: e.target.value === 'http' ? 'http' : 'https',
                            verify_ssl: e.target.value === 'http' ? false : editForm.verify_ssl,
                          })
                        }
                        aria-label="プロトコル"
                        className="vcenter-endpoint-edit__protocol"
                      >
                        <option value="https">HTTPS</option>
                        <option value="http">HTTP</option>
                      </select>
                      <div className="vcenter-endpoint-edit__host-row">
                        <input
                          value={editForm.host}
                          onChange={(e) => setEditForm({ ...editForm, host: e.target.value })}
                          aria-label="ホスト"
                          className="vcenter-endpoint-edit__host"
                        />
                        <span aria-hidden="true">:</span>
                        <input
                          type="number"
                          value={editForm.port}
                          onChange={(e) => setEditForm({ ...editForm, port: Number(e.target.value) })}
                          aria-label="ポート"
                          className="vcenter-endpoint-edit__port"
                        />
                      </div>
                    </div>
                  </td>
                  <td>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={editForm.protocol === 'https' && editForm.verify_ssl}
                        disabled={editForm.protocol !== 'https'}
                        onChange={(e) =>
                          setEditForm({ ...editForm, verify_ssl: e.target.checked })
                        }
                      />
                    </label>
                  </td>
                  <td>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={editForm.is_enabled}
                        onChange={(e) => setEditForm({ ...editForm, is_enabled: e.target.checked })}
                      />
                    </label>
                  </td>
                  <td className="vcenter-credentials-edit">
                    <input
                      value={editForm.username}
                      onChange={(e) => setEditForm({ ...editForm, username: e.target.value })}
                      aria-label="ユーザー"
                      placeholder="ユーザー名"
                    />
                    <input
                      type="password"
                      value={editForm.password}
                      onChange={(e) => setEditForm({ ...editForm, password: e.target.value })}
                      aria-label="パスワード"
                      placeholder="パスワード（変更しない場合は空欄）"
                    />
                  </td>
                  <td className="actions">
                    <button type="button" className="btn btn--filled" onClick={() => void saveEdit()}>
                      保存
                    </button>
                    <button type="button" className="btn btn--gray" onClick={cancelEdit}>
                      キャンセル
                    </button>
                  </td>
                </tr>
              ) : (
                <tr key={v.id}>
                  <td>{v.name}</td>
                  <td>
                    {v.protocol}://{v.host}:{v.port}
                  </td>
                  <td className="vcenter-list__flag">{v.protocol === 'https' && v.verify_ssl ? 'はい' : 'いいえ'}</td>
                  <td className="vcenter-list__flag">
                    <span className={v.is_enabled ? 'badge badge--success' : 'badge'}>{v.is_enabled ? '有効' : '無効'}</span>
                  </td>
                  <td>{v.username}</td>
                  {!editingId && (
                    <td>
                      <InventoryStatusCell
                        status={inventoryById.get(v.id)}
                        availability={inventory === 'error' ? 'error' : inventory ? 'ready' : 'loading'}
                        connectionEnabled={v.is_enabled}
                        timeZone={timeZone}
                      />
                      {inventory && inventory !== 'error' && (
                        <ConfigReadStatus
                          status={inventoryById.get(v.id)}
                          collectionEnabled={inventory.config_enabled}
                          connectionEnabled={v.is_enabled}
                          timeZone={timeZone}
                        />
                      )}
                      {inventory && inventory !== 'error' && inventory.dvs_enabled !== undefined && (
                        <DvsReadStatus
                          status={inventoryById.get(v.id)}
                          collectionEnabled={inventory.dvs_enabled}
                          configEnabled={inventory.config_enabled}
                          connectionEnabled={v.is_enabled}
                          timeZone={timeZone}
                        />
                      )}
                      {inventory && inventory !== 'error' && inventory.state_enabled !== undefined && (
                        <StateReadStatus
                          status={inventoryById.get(v.id)}
                          collectionEnabled={inventory.state_enabled}
                          connectionEnabled={v.is_enabled}
                          timeZone={timeZone}
                        />
                      )}
                      {inventory && inventory !== 'error' && inventory.pnic_enabled !== undefined && (
                        <PnicReadStatus
                          status={inventoryById.get(v.id)}
                          collectionEnabled={inventory.pnic_enabled}
                          stateEnabled={inventory.state_enabled ?? true}
                          connectionEnabled={v.is_enabled}
                          timeZone={timeZone}
                        />
                      )}
                      {inventory && inventory !== 'error' &&
                        (inventory.mount_enabled !== undefined || inventory.mapping_enabled !== undefined) && (
                        <StorageRecordStatus
                          status={inventoryById.get(v.id)}
                          mountEnabled={inventory.mount_enabled}
                          mappingEnabled={inventory.mapping_enabled}
                          connectionEnabled={v.is_enabled}
                          timeZone={timeZone}
                        />
                      )}
                    </td>
                  )}
                  <td className="actions">
                    {canTest && (
                      <button
                        type="button"
                        className="btn btn--gray"
                        // disabled にするとフォーカスが外れるため aria-disabled にして押しても何もしない
                        aria-disabled={testingIds.has(v.id) ? 'true' : undefined}
                        onClick={() => void test(v.id)}
                      >
                        {testingIds.has(v.id) ? 'テスト中…' : '接続テスト'}
                      </button>
                    )}
                    {canEdit && (
                      <>
                        <button type="button" className="btn btn--gray" onClick={() => startEdit(v)}>
                          編集
                        </button>
                        <button
                          type="button"
                          className="btn btn--gray"
                          onClick={() => void toggleEnabled(v)}
                        >
                          {v.is_enabled ? '無効にする' : '有効にする'}
                        </button>
                        <button type="button" className="btn btn--danger" onClick={() => void remove(v)}>
                          削除
                        </button>
                      </>
                    )}
                    {canTest && <ConnectionTestStatus result={testResults[v.id]} />}
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
      </div>
      {confirmDialog}
    </div>
  )
}

function InventoryStatusCell({
  status, availability, connectionEnabled, timeZone,
}: {
  status?: InventoryVCenterStatus
  availability: 'ready' | 'loading' | 'error'
  connectionEnabled: boolean
  timeZone: string
}) {
  const disabled = !(status?.is_enabled ?? connectionEnabled)
  if (!status) {
    const message = { ready: '—', loading: '読み込み中…', error: '取得できません' }[availability]
    return (
      <div className="vcenter-inventory-status" role="group" aria-label="関係の収集">
        {disabled && <div>接続が無効のため収集しません</div>}
        <div>{message}</div>
      </div>
    )
  }

  const showTime = (at: string | null) => at ? <time dateTime={at}>{formatIsoInTimeZone(at, timeZone)}</time> : '—'
  const { last_success_at, last_failure_at, last_error, last_warning, last_warning_at, object_count, relation_count } = status
  const failureState = getCollectionFailureState(last_success_at, last_failure_at)

  return (
    <div className="vcenter-inventory-status" role="group" aria-label="関係の収集">
      {failureState === 'current' && <CurrentCollectionFailure />}
      {disabled && <div>接続が無効のため収集しません</div>}
      <div>最後の成功 {last_success_at ? showTime(last_success_at) : '未収集'}</div>
      <CollectionFailure
        state={failureState}
        targetName={status.vcenter_name}
        lastSuccessAt={last_success_at}
        lastFailureAt={last_failure_at}
        error={last_error}
        timeZone={timeZone}
        showFailureTime
        hideCurrentLabel
      />
      {(last_warning_at || last_warning) && (
        <div>警告 {showTime(last_warning_at)}{last_warning && <div>{last_warning}</div>}</div>
      )}
      <div>管理対象 {object_count ?? '—'} 件、関係 {relation_count ?? '—'} 件</div>
    </div>
  )
}


/**
 * 接続テストの結果。読み上げられるよう、結果が無いときも空の status を置いておく
 * （内容と一緒に挿入した live region は読み上げられないことがある）。
 */
function ConnectionTestStatus({ result }: { result: ConnectionTestResult | undefined }) {
  return (
    <div className="vcenter-test-result" role="status">
      {result && (
        <>
          <p className={result.ok ? 'vcenter-test-result__ok' : 'vcenter-test-result__error'}>{result.message}</p>
          {result.ok && result.recommendation && <p className="vcenter-test-result__note">{result.recommendation}</p>}
        </>
      )}
    </div>
  )
}

const CONFIG_FLAGS = 'スケジューラ、関係の収集、または構成の読み取り'

function ConfigReadStatus({ status, collectionEnabled, connectionEnabled, timeZone }: {
  status?: InventoryVCenterStatus
  collectionEnabled: boolean
  connectionEnabled: boolean
  timeZone: string
}) {
  const deferred = status?.config_deferred_count
  return (
    <ReadStatus
      label="構成の読み取り"
      className="vcenter-config-status"
      flagsLabel={CONFIG_FLAGS}
      status={status}
      record={{
        success: status?.config_last_success_at ?? null,
        failure: status?.config_last_failure_at ?? null,
        error: status?.config_last_error ?? null,
        warning: status?.config_last_warning ?? null,
        warningAt: status?.config_last_warning_at ?? null,
      }}
      collectionEnabled={collectionEnabled}
      connectionEnabled={connectionEnabled}
      timeZone={timeZone}
      extra={deferred != null ? <div>読み残した VM {deferred} 台</div> : null}
    />
  )
}

/**
 * 分散スイッチと分散ポートグループの構成の読み取り（Issue #567。既定で無効）。成否は構成の読み取りと別に記録する。
 * 読む対象が無い vCenter では読まないので、「未収集」と区別する。
 */
function DvsReadStatus({ status, collectionEnabled, configEnabled, connectionEnabled, timeZone }: {
  status?: InventoryVCenterStatus
  collectionEnabled: boolean
  configEnabled: boolean
  connectionEnabled: boolean
  timeZone: string
}) {
  const count = status?.config_dvs_object_count
  return (
    <ReadStatus
      label="分散スイッチの読み取り"
      className="vcenter-dvs-status"
      flagsLabel={CONFIG_FLAGS}
      disabledSetting={configEnabled ? 'INVENTORY_CONFIG_DVS_ENABLED' : undefined}
      briefWhenDisabled
      skippedReason={status?.config_dvs_has_targets === false ? '分散ポートグループが見えないため、読み取っていません' : undefined}
      status={status}
      record={{
        success: status?.config_dvs_last_success_at ?? null,
        failure: status?.config_dvs_last_failure_at ?? null,
        error: status?.config_dvs_last_error ?? null,
        warning: status?.config_dvs_last_warning ?? null,
        warningAt: status?.config_dvs_last_warning_at ?? null,
      }}
      collectionEnabled={collectionEnabled}
      connectionEnabled={connectionEnabled}
      timeZone={timeZone}
      extra={count != null ? <div>分散スイッチと分散ポートグループ {count} 件</div> : null}
    />
  )
}

const STATE_FLAGS = 'スケジューラ、関係の収集、または状態の読み取り'

/** VM とホストの状態の読み取り（Issue #564）。対象ごとの状態は Issue #553 の詳細画面で出す。 */
function StateReadStatus({ status, collectionEnabled, connectionEnabled, timeZone }: {
  status?: InventoryVCenterStatus
  collectionEnabled: boolean
  connectionEnabled: boolean
  timeZone: string
}) {
  const count = status?.state_object_count
  return (
    <ReadStatus
      label="状態の読み取り"
      className="vcenter-state-status"
      flagsLabel={STATE_FLAGS}
      status={status}
      record={{
        success: status?.state_last_success_at ?? null,
        failure: status?.state_last_failure_at ?? null,
        error: status?.state_last_error ?? null,
        warning: status?.state_last_warning ?? null,
        warningAt: status?.state_last_warning_at ?? null,
      }}
      collectionEnabled={collectionEnabled}
      connectionEnabled={connectionEnabled}
      timeZone={timeZone}
      extra={count != null ? <div>VM とホスト {count} 件</div> : null}
    />
  )
}

/** ホストの物理 NIC のリンクの読み取り（Issue #567。既定で無効）。成否は状態の読み取りと別に記録する。 */
function PnicReadStatus({ status, collectionEnabled, stateEnabled, connectionEnabled, timeZone }: {
  status?: InventoryVCenterStatus
  collectionEnabled: boolean
  stateEnabled: boolean
  connectionEnabled: boolean
  timeZone: string
}) {
  const count = status?.state_pnic_object_count
  return (
    <ReadStatus
      label="物理 NIC の読み取り"
      className="vcenter-pnic-status"
      flagsLabel={STATE_FLAGS}
      // 既定で無効なので、有効のときより行を高くしないよう、設定の名前だけにする
      disabledSetting={stateEnabled ? 'INVENTORY_STATE_PNIC_ENABLED' : undefined}
      briefWhenDisabled
      status={status}
      record={{
        success: status?.state_pnic_last_success_at ?? null,
        failure: status?.state_pnic_last_failure_at ?? null,
        error: status?.state_pnic_last_error ?? null,
        warning: status?.state_pnic_last_warning ?? null,
        warningAt: status?.state_pnic_last_warning_at ?? null,
      }}
      collectionEnabled={collectionEnabled}
      connectionEnabled={connectionEnabled}
      timeZone={timeZone}
      extra={count != null ? <div>物理 NIC {count} 件</div> : null}
    />
  )
}

const storageJobs = { mount: 'マウント', mapping: 'LUN の対応' } as const

/**
 * ホストごとのマウントの記録と、データストアと LUN の対応の記録（Issue #562）を 1 つの欄にまとめる。
 * 普段は 1 行ずつ（最後の成功と件数）にし、失敗・警告があるときだけその行に詳細を折りたたんで添える
 * （一覧の行を高くしない）。件数はマウントの組（ホストとデータストア）と、開いている対応の数。
 */
function StorageRecordStatus({ status, mountEnabled, mappingEnabled, connectionEnabled, timeZone }: {
  status?: InventoryVCenterStatus
  mountEnabled: boolean | undefined
  mappingEnabled: boolean | undefined
  connectionEnabled: boolean
  timeZone: string
}) {
  const label = 'ストレージの記録'
  const jobs = (['mount', 'mapping'] as const).filter((job) => (job === 'mount' ? mountEnabled : mappingEnabled) !== undefined)
  const connected = status?.is_enabled ?? connectionEnabled
  const collecting = (job: keyof typeof storageJobs) => (job === 'mount' ? mountEnabled : mappingEnabled) === true
  const allOff = !connected || jobs.every((job) => !collecting(job))
  return (
    <div className="vcenter-inventory-status vcenter-storage-status" role="group" aria-label={label}>
      <strong>{label}</strong>
      {allOff ? (
        <div>
          無効（{!connected ? '接続' : 'スケジューラ、関係の収集、またはストレージの記録の設定'}が無効のため収集しません）
        </div>
      ) : (
        <ul className="vcenter-storage-status__lines">
          {jobs.map((job) => (
            <li key={job}>
              {collecting(job)
                ? <StorageJobLine job={job} status={status} timeZone={timeZone} />
                : `${storageJobs[job]}: 無効`}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function StorageJobLine({ job, status, timeZone }: {
  job: keyof typeof storageJobs
  status?: InventoryVCenterStatus
  timeZone: string
}) {
  const name = storageJobs[job]
  const success = status?.[`${job}_last_success_at`] ?? null
  const failure = status?.[`${job}_last_failure_at`] ?? null
  const error = status?.[`${job}_last_error`] ?? null
  const warning = status?.[`${job}_last_warning`] ?? null
  const warningAt = status?.[`${job}_last_warning_at`] ?? null
  const count = status?.[`${job}_object_count`]
  const failureState = getCollectionFailureState(success, failure)
  const showTime = (at: string) => <time dateTime={at}>{formatIsoInTimeZone(at, timeZone)}</time>
  const summary = success
    ? <>最後の成功 {showTime(success)}{count != null && `・${count} 件`}</>
    : '未収集'
  const hasWarning = Boolean(warningAt || warning)
  const hasFailure = failureState !== 'unknown' || Boolean(error)
  if (!hasWarning && !hasFailure) return <>{name}: {summary}</>
  return (
    <details>
      <summary>
        {name}:{' '}
        {failureState === 'current' ? <CurrentCollectionFailure /> : hasFailure ? '過去の失敗あり' : '警告あり'}{' '}
        {summary}
      </summary>
      <CollectionFailure
        state={failureState}
        targetName={`${status?.vcenter_name ?? ''} の${name}の記録`}
        lastSuccessAt={success}
        lastFailureAt={failure}
        error={error}
        timeZone={timeZone}
        showFailureTime={hasFailure}
        hideCurrentLabel
      />
      {hasWarning && <div>警告 {warningAt ? showTime(warningAt) : '—'}{warning && <div>{warning}</div>}</div>}
    </details>
  )
}

/** 設定の名前。狭い欄では「_」の後で折り返す（語の途中で切らず、行の数も減らす）。 */
function SettingName({ name }: { name: string }) {
  return name.split(/(?<=_)/).map((part, i) => <Fragment key={part}>{i > 0 && <wbr />}{part}</Fragment>)
}

/** 関係の収集の下に並べる読み取り（構成・分散スイッチ・状態・物理 NIC）の最後の成功・失敗・警告。 */
function ReadStatus({
  label, className, flagsLabel, status, record, collectionEnabled, connectionEnabled, timeZone, extra, disabledSetting, briefWhenDisabled = false, skippedReason,
}: {
  label: string
  className: string
  flagsLabel: string
  status?: InventoryVCenterStatus
  record: {
    success: string | null
    failure: string | null
    error: string | null
    warning: string | null
    warningAt: string | null
  }
  collectionEnabled: boolean
  connectionEnabled: boolean
  timeZone: string
  extra: ReactNode
  /** 収集が無効のとき、``flagsLabel`` の文の代わりに出す設定の名前 */
  disabledSetting?: string
  /** 無効で一度も読めていなければ「最後の成功 未収集」を省く（既定で無効の読み取りで、一覧の行を高くしない） */
  briefWhenDisabled?: boolean
  /** 有効でも読んでいない理由（読む対象が無い）。あれば、失敗中と「最後の成功 未収集」の代わりに出す */
  skippedReason?: string
}) {
  const { success, failure, error, warning, warningAt } = record
  const enabled = status?.is_enabled ?? connectionEnabled
  const disabledReason = !enabled ? '接続が無効のため収集しません' : !collectionEnabled
    ? disabledSetting ? <SettingName name={disabledSetting} /> : `${flagsLabel}が無効のため収集しません`
    : null
  const failureState = getCollectionFailureState(success, failure)
  const showTime = (at: string) => <time dateTime={at}>{formatIsoInTimeZone(at, timeZone)}</time>

  return (
    <div className={`vcenter-inventory-status ${className}`} role="group" aria-label={label}>
      <strong>{label}</strong>
      {disabledReason && <div>無効（{disabledReason}）</div>}
      {!disabledReason && skippedReason && <div>{skippedReason}</div>}
      {!disabledReason && !skippedReason && failureState === 'current' && <CurrentCollectionFailure />}
      {(success || (disabledReason ? !briefWhenDisabled : !skippedReason)) && <div>最後の成功 {success ? showTime(success) : '未収集'}</div>}
      <CollectionFailure
        state={failureState}
        targetName={`${status?.vcenter_name ?? ''} の${label}`}
        lastSuccessAt={success}
        lastFailureAt={failure}
        error={error}
        timeZone={timeZone}
        showFailureTime
        hideCurrentLabel
      />
      {(warningAt || warning) && (
        <div>警告 {warningAt ? showTime(warningAt) : '—'}{warning && <div>{warning}</div>}</div>
      )}
      {extra}
    </div>
  )
}
