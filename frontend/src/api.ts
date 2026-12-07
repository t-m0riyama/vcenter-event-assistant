import { fetchWithActivity } from './userActivity'
import { MUTATION_NETWORK_ERROR_MESSAGE, NETWORK_ERROR_MESSAGE } from './utils/errors'

export const GENERIC_API_ERROR =
  'リクエストに失敗しました。時間をおいて再度お試しください。'
export const SESSION_EXPIRED_MESSAGE = 'ログインの有効期限が切れました。再度ログインしてください。'
export const FORBIDDEN_MESSAGE = 'この操作を行う権限がありません。'
export { MUTATION_NETWORK_ERROR_MESSAGE, NETWORK_ERROR_MESSAGE }
/** 4xx で、表示できる理由が応答に無いとき。待っても直らないので「時間をおいて」とは書かない。 */
export const REQUEST_REJECTED_MESSAGE = 'リクエストを処理できませんでした。入力内容や画面の状態を確認してください。'
export const NOT_FOUND_MESSAGE = '対象が見つかりませんでした。削除された可能性があります。画面を更新して確認してください。'

/**
 * 応答が届かなかった要求の失敗。``message`` は利用者向けの文言で、元の例外は ``cause`` に残す。
 * ``mutation`` は変更の要求か（反映されたかわからないことを伝え、「時間をおいて再度」とは書かない）。
 */
export class NetworkError extends Error {
  readonly mutation: boolean
  constructor(cause: unknown, mutation = false) {
    super(mutation ? MUTATION_NETWORK_ERROR_MESSAGE : NETWORK_ERROR_MESSAGE, { cause })
    this.name = 'NetworkError'
    this.mutation = mutation
  }
}

/** ``notice`` はログイン画面に出す理由（省略するとセッション切れの文言）。 */
type UnauthorizedListener = (notice?: string) => void
const unauthorizedListeners = new Set<UnauthorizedListener>()

/**
 * API が 401（未ログイン・セッション切れ）を返したときに呼ばれる関数を登録する。
 * ログイン画面へ戻すために認証ゲートが使う。戻り値で登録を解除する。
 */
type PrincipalListener = (principalId: string) => void
const principalListeners = new Set<PrincipalListener>()

/**
 * 認証済みの応答が示す利用者とセッション（``X-VEA-Principal``）を受け取る関数を登録する。別のタブで
 * ログインし直すと（別のアカウントでも、ロール変更後の同じアカウントでも）、401 にならずに新しいセッションで
 * 成功し続けるため、認証ゲートが表示中の利用者と照合する。
 */
export function onPrincipalSeen(listener: PrincipalListener): () => void {
  principalListeners.add(listener)
  return () => {
    principalListeners.delete(listener)
  }
}

export const PRINCIPAL_SWITCHED_MESSAGE =
  '別のタブで利用者が切り替わりました。画面を新しい利用者に合わせて更新します。'

/** 画面に表示中の利用者とセッション（``/api/auth/me`` の ``principal_id``）。認証ゲートが設定する。 */
let expectedPrincipal: string | null = null

export function setExpectedPrincipal(principalId: string | null): void {
  expectedPrincipal = principalId
}

/**
 * 操作の報告を付けて送り、応答が示す利用者を通知する。表示中の利用者と違う利用者の応答は、要求した
 * 画面（前の利用者のもの）に渡さずにエラーにする。照合が済むまで別の利用者のデータを表示しないため。
 */
async function send(path: string, init: RequestInit, principalId?: string, readOnly = false): Promise<Response> {
  let r: Response
  try {
    r = await fetchWithActivity(path, {
      ...init,
      headers: {
        ...(init.headers as Record<string, string>),
        ...(principalId === undefined ? expectedPrincipalHeaders() : { 'X-VEA-Expected-Principal': principalId }),
      },
    })
  } catch (e) {
    // fetch は応答が届かないと TypeError で失敗する。中止（AbortError の DOMException）はそのまま返す
    // GET 以外は、何も変えないと呼び出し側が示したもの（``apiQuery`` など）を除いて変更の要求として扱う
    if (e instanceof TypeError) throw new NetworkError(e, !readOnly && !['GET', 'HEAD'].includes((init.method ?? 'GET').toUpperCase()))
    throw e
  }
  if (principalMismatched(r)) throw new Error(PRINCIPAL_SWITCHED_MESSAGE)
  return r
}

/**
 * 表示中の利用者をサーバに伝えるヘッダ。サーバは Cookie の利用者と違えば要求を実行せずに 409 で断る
 * （応答を捨てるだけでは、変更系の要求が別の利用者として実行されてしまうため）。
 */
export function expectedPrincipalHeaders(): Record<string, string> {
  return expectedPrincipal ? { 'X-VEA-Expected-Principal': expectedPrincipal } : {}
}

/**
 * ``fetch`` を通らないブラウザ自身の要求（ファイルのダウンロードなど）の直前に呼び、送る URL を返す。
 * 先にセッションと表示中の利用者を確かめ（401 ならログイン画面へ、別の利用者なら照合して例外）、
 * URL にも表示中の利用者を付けてサーバに照合させる（確かめた後に切り替わっても別の利用者として実行しない）。
 * 値は利用者とセッションの行の ID で、Cookie のトークンのような資格情報ではない。
 */
export async function prepareBrowserRequest(url: string): Promise<string> {
  await apiGet<unknown>('/api/auth/me')
  if (!expectedPrincipal) return url
  const separator = url.includes('?') ? '&' : '?'
  return `${url}${separator}vea_expected_principal=${encodeURIComponent(expectedPrincipal)}`
}

/** 応答が示す利用者を通知し、表示中の利用者と違えば true を返す。 */
export function principalMismatched(r: Response): boolean {
  const principalId = r.headers.get('X-VEA-Principal')
  if (!principalId) return false
  principalListeners.forEach((listener) => listener(principalId))
  return Boolean(expectedPrincipal && principalId !== expectedPrincipal)
}

/**
 * セッションが無効になった可能性を認証ゲートに伝える。``notice`` はログイン画面に出す理由
 * （自分のセッションも失効させる操作の後など。省略するとセッション切れの文言）。
 */
export function notifyUnauthorized(notice?: string): void {
  unauthorizedListeners.forEach((listener) => listener(notice))
}

export function onUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener)
  return () => {
    unauthorizedListeners.delete(listener)
  }
}

function headers(): Record<string, string> {
  return { Accept: 'application/json' }
}

/** 変更系 API 用ヘッダー（Cookie 認証の CSRF 対策。サーバの CsrfMiddleware が検査する）。 */
function mutationHeaders(): Record<string, string> {
  return {
    ...headers(),
    'Content-Type': 'application/json',
    'X-Requested-With': 'XMLHttpRequest',
  }
}

// 要求は fetchWithActivity で送る。利用者が操作していないときの要求（定期更新）は、
// サーバでセッションの無操作期限を延ばさない

/** ブラウザ既定キャッシュで GET が古い JSON を返すのを防ぐ */
const fetchNoStore: RequestInit = { cache: 'no-store' }

function responseDetail(text: string): unknown {
  try {
    const body: unknown = JSON.parse(text)
    if (body && typeof body === 'object' && 'detail' in body) {
      return body.detail
    }
  } catch {
    // JSON でなければ detail は無い（本文は画面に出さない）
  }
  return null
}

/** 検証エラーの 1 件。``field`` は loc から body・query・path を除いて . でつないだもの（無ければ空）。 */
export type ValidationIssue = { field: string; message: string }

function ctxValue(entry: object, key: string): unknown {
  return 'ctx' in entry && entry.ctx && typeof entry.ctx === 'object' && key in entry.ctx
    ? (entry.ctx as Record<string, unknown>)[key]
    : undefined
}

/** Pydantic の ``type`` と ``ctx`` から日本語の理由を作る。知らない型は ``msg`` をそのまま使う。 */
function validationReason(entry: object, msg: string): string {
  const type = 'type' in entry && typeof entry.type === 'string' ? entry.type : ''
  const limit = (key: string) => {
    const value = ctxValue(entry, key)
    return typeof value === 'number' || typeof value === 'string' ? String(value) : null
  }
  switch (type) {
    case 'missing':
      return '入力してください'
    case 'string_too_short': {
      const min = limit('min_length')
      return !min || min === '1' ? '入力してください' : `${min} 文字以上で入力してください`
    }
    case 'string_too_long': {
      const max = limit('max_length')
      return max ? `${max} 文字以内で入力してください` : msg
    }
    case 'greater_than_equal':
      return limit('ge') ? `${limit('ge')} 以上の値を入力してください` : msg
    case 'less_than_equal':
      return limit('le') ? `${limit('le')} 以下の値を入力してください` : msg
    case 'greater_than':
      return limit('gt') ? `${limit('gt')} より大きい値を入力してください` : msg
    case 'less_than':
      return limit('lt') ? `${limit('lt')} より小さい値を入力してください` : msg
    case 'int_parsing':
    case 'int_type':
    case 'int_from_float':
      return '整数で入力してください'
    case 'float_parsing':
    case 'float_type':
      return '数値で入力してください'
    case 'literal_error':
    case 'enum':
      return '選択肢から選んでください'
    case 'bool_parsing':
    case 'bool_type':
      return 'true か false で指定してください'
    case 'string_type':
      return '文字列で入力してください'
    case 'string_pattern_mismatch':
      return '形式が正しくありません'
    case 'datetime_parsing':
    case 'datetime_from_date_parsing':
    case 'datetime_type':
    case 'timezone_aware':
      return '日時の形式（例: 2026-12-07T09:00:00+09:00）で入力してください'
    case 'date_parsing':
    case 'date_from_datetime_parsing':
    case 'date_type':
      return '日付の形式（例: 2026-12-07）で入力してください'
    case 'uuid_parsing':
    case 'uuid_type':
      return 'ID の形式が正しくありません'
    case 'too_short': {
      const min = limit('min_length')
      return min ? `${min} 件以上を指定してください` : msg
    }
    case 'too_long': {
      const max = limit('max_length')
      return max ? `${max} 件以内で指定してください` : msg
    }
    case 'extra_forbidden':
      return 'この項目は指定できません'
    case 'json_invalid':
      return '送信内容の JSON が正しくありません'
    case 'dict_type':
    case 'model_type':
    case 'model_attributes_type':
      return '形式が正しくありません'
    case 'list_type':
      return '配列で指定してください'
    case 'value_error':
      return msg.replace(/^Value error, /, '')
    case 'assertion_error':
      return msg.replace(/^Assertion failed, /, '')
    default:
      return msg
  }
}

/** FastAPI の 422 の ``detail``（配列）を項目ごとの理由にする。配列でなければ空。 */
export function validationIssues(detail: unknown): ValidationIssue[] {
  if (!Array.isArray(detail)) return []
  return detail.flatMap((entry: unknown) => {
    if (!entry || typeof entry !== 'object' || !('msg' in entry) || typeof entry.msg !== 'string') return []
    const field = 'loc' in entry && Array.isArray(entry.loc)
      ? entry.loc.filter((part: unknown, index: number) => !(index === 0 && ['body', 'query', 'path'].includes(String(part)))).join('.')
      : ''
    return [{ field, message: validationReason(entry, entry.msg) }]
  })
}

/** 検証エラーを「項目: 理由」の形に整える。``labels`` は項目（``field``）から画面のラベルへの対応。 */
export function formatValidationDetail(detail: unknown, labels: Readonly<Record<string, string>> = {}): string | null {
  const lines = validationIssues(detail).map(({ field, message }) => {
    const label = labels[field] ?? field
    return label ? `${label}: ${message}` : message
  })
  return lines.length > 0 ? lines.join(' / ') : null
}

/**
 * 失敗した応答の利用者向けの文言。応答の本文はそのまま出さない（JSON やプロキシの HTML が出るため）。
 *
 * - 5xx と 429: 待てば直る可能性があるので「時間をおいて」の文言
 * - 401・403: ログインし直し・権限の文言
 * - 400・409・413・422: ``detail`` が文字列ならそれを、検証エラーの配列なら「項目: 理由」を出す
 * - 404: 対象が見つからない文言
 * - ほかの 4xx と、上で理由を取り出せないとき: 入力や画面の状態を確かめる文言
 */
function responseErrorMessage(status: number, detail: unknown): string {
  if (status === 401) {
    notifyUnauthorized()
    return SESSION_EXPIRED_MESSAGE
  }
  if (status === 403) {
    return FORBIDDEN_MESSAGE
  }
  if (status >= 500 || status === 429) {
    return GENERIC_API_ERROR
  }
  if ([400, 409, 413, 422].includes(status)) {
    if (typeof detail === 'string' && detail.trim()) return detail
    const formatted = formatValidationDetail(detail)
    if (formatted) return formatted
  }
  if (status === 404) {
    return NOT_FOUND_MESSAGE
  }
  return REQUEST_REJECTED_MESSAGE
}

/** API の失敗。``message`` は利用者向けの文言。 */
export class ApiError extends Error {
  /** HTTP の状態コード。 */
  readonly status: number
  /** サーバが理由を見分けられるよう付けた ``X-VEA-Error-Code``（なければ null）。 */
  readonly errorCode: string | null
  /** ``Retry-After``（秒）。ヘッダが無い・秒数として読めないときは null。 */
  readonly retryAfterSeconds: number | null
  /** サーバーの JSON 応答に含まれる detail。 */
  readonly detail: unknown

  constructor(
    message: string,
    status: number,
    errorCode: string | null,
    retryAfterSeconds: number | null = null,
    detail: unknown = null,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.errorCode = errorCode
    this.retryAfterSeconds = retryAfterSeconds
    this.detail = detail
  }
}

async function apiError(r: Response): Promise<ApiError> {
  const retryAfter = Number(r.headers.get('Retry-After'))
  const body = await r.text()
  const detail = responseDetail(body)
  return new ApiError(
    responseErrorMessage(r.status, detail),
    r.status,
    r.headers.get('X-VEA-Error-Code'),
    Number.isFinite(retryAfter) && retryAfter >= 0 && r.headers.get('Retry-After') !== null ? retryAfter : null,
    detail,
  )
}

/** Retry-After が無ければ 3 秒、値が大きくても最大 10 秒待つ。 */
export async function waitForRetryAfter(seconds: number | null, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted()
  await new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer)
      reject(signal?.reason)
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, Math.min((seconds ?? 3) * 1000, 10_000))
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

type BlobRequest = { signal?: AbortSignal } & (
  | { method?: 'GET' }
  | { method: 'POST'; body: unknown }
)

function attachmentFilename(disposition: string): string | null {
  let filename = null
  const parameters = disposition.matchAll(/;\s*([^=;\s]+)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^";\s]+))/g)
  for (const [, name, quoted, token] of parameters) {
    if (name.toLowerCase() === 'filename') {
      filename = quoted?.replace(/\\(.)/g, '$1') ?? token
    } else if (name.toLowerCase() === 'filename*' && token) {
      const encoded = /^UTF-8'[^']*'(.+)$/i.exec(token)?.[1]
      if (!encoded) continue
      try {
        return decodeURIComponent(encoded)
      } catch {
        // 拡張形式を読めない場合は通常のファイル名を使う。
      }
    }
  }
  return filename || null
}

/** ファイルと添付名を受け取る。503 のときだけ待って 1 回再試行する。 */
export async function apiFetchBlob(
  path: string,
  options: BlobRequest = {},
): Promise<{ blob: Blob; filename: string | null }> {
  const { method = 'GET', signal } = options
  const principal = expectedPrincipal
  const init: RequestInit = {
    ...fetchNoStore,
    method,
    signal,
    headers: {
      ...(options.method === 'POST' ? mutationHeaders() : {}),
      Accept: '*/*',
    },
    ...(options.method === 'POST' ? { body: JSON.stringify(options.body) } : {}),
  }
  const call = async () => {
    signal?.throwIfAborted()
    if (expectedPrincipal !== principal) throw new Error(PRINCIPAL_SWITCHED_MESSAGE)
    // ファイルの取得（書き出しの POST を含む）は何も変えない
    const r = await send(path, init, undefined, true)
    if (!r.ok) throw await apiError(r)
    const disposition = r.headers.get('Content-Disposition') ?? ''
    return { blob: await r.blob(), filename: attachmentFilename(disposition) }
  }
  try {
    return await call()
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 503) throw e
    await waitForRetryAfter(e.retryAfterSeconds, signal)
    return call()
  }
}

/** JSON GET（``cache: 'no-store'``）。 */
export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await send(path, { ...fetchNoStore, headers: headers(), ...(signal && { signal }) })
  if (!r.ok) throw await apiError(r)
  return r.json() as Promise<T>
}

/** JSON の POST を送る。``readOnly`` は何も変えない問い合わせか（通信断の文言を分ける）。204 は ``undefined`` を返す。 */
async function postJson<T>(path: string, body: unknown, principalId: string | undefined, signal: AbortSignal | undefined, readOnly: boolean): Promise<T> {
  const r = await send(path, {
    ...fetchNoStore,
    method: 'POST',
    headers: mutationHeaders(),
    body: JSON.stringify(body),
    ...(signal && { signal }),
  }, principalId, readOnly)
  if (!r.ok) throw await apiError(r)
  if (r.status === 204) return undefined as T
  return r.json() as Promise<T>
}

/** JSON POST（変更の要求）。204 の場合は body なしとして ``undefined`` を返す。 */
export async function apiPost<T>(path: string, body: unknown, principalId?: string, signal?: AbortSignal): Promise<T> {
  return postJson<T>(path, body, principalId, signal, false)
}

/**
 * 何も変えない JSON POST（表示の集計・プレビュー・接続のテストなど、条件が長くて GET にできない問い合わせ）。
 * 通信断のときは、反映されたかわからないとは言わずに「時間をおいて再度」の文言にする。変更の要求には使わない。
 */
export async function apiQuery<T>(
  path: string,
  body: unknown,
  options: { principalId?: string; signal?: AbortSignal } = {},
): Promise<T> {
  return postJson<T>(path, body, options.principalId, options.signal, true)
}

/**
 * multipart/form-data POST（ファイルアップロード用）。
 *
 * ``Content-Type`` はブラウザに boundary 付きで設定させるため、明示的に指定しない。
 */
export async function apiPostForm<T>(path: string, body: FormData): Promise<T> {
  const r = await send(path, {
    ...fetchNoStore,
    method: 'POST',
    headers: { ...headers(), 'X-Requested-With': 'XMLHttpRequest' },
    body,
  })
  if (!r.ok) throw await apiError(r)
  if (r.status === 204) return undefined as T
  return r.json() as Promise<T>
}

/** JSON PATCH。 */
export async function apiPatch<T>(path: string, body: unknown): Promise<T> {
  const r = await send(path, {
    ...fetchNoStore,
    method: 'PATCH',
    headers: mutationHeaders(),
    body: JSON.stringify(body),
  })
  if (!r.ok) throw await apiError(r)
  return r.json() as Promise<T>
}

/** JSON DELETE。 */
export async function apiDelete(path: string): Promise<void> {
  const r = await send(path, {
    ...fetchNoStore,
    method: 'DELETE',
    headers: mutationHeaders(),
  })
  if (!r.ok) throw await apiError(r)
}

/** JSON PUT. */
export async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const r = await send(path, { ...fetchNoStore, method: 'PUT', headers: mutationHeaders(), body: JSON.stringify(body) })
  if (!r.ok) throw await apiError(r)
  return r.json() as Promise<T>
}
