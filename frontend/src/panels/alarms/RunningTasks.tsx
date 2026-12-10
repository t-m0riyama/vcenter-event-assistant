import { useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { apiGet, ApiError } from '../../api'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'
import { formatDurationMs } from '../timeline/timelineModel'
import { AlarmFetchError } from './AlarmFetchError'
import { isPreviousStatus, observationLabels, observationStatusSchema } from './observation'
import { useAlarmRequest } from './useAlarmRequest'

const sourceSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  status: observationStatusSchema,
  last_success_at: z.string().nullable(),
  running_count: z.number().nullable(),
  queued_count: z.number().nullable(),
  long_count: z.number().nullable(),
  truncated: z.boolean(),
  dropped_count: z.number(),
})
const summarySchema = z.object({
  status: z.enum(['disabled', 'unavailable', 'partial', 'ready']),
  running_count: z.number(),
  queued_count: z.number(),
  long_count: z.number(),
  vcenters: z.array(sourceSchema),
})
const taskSchema = z.object({
  vcenter_id: z.string(),
  task_key: z.string(),
  operation: z.string(),
  state: z.enum(['queued', 'running']),
  entity_moid: z.string().nullable().optional(),
  entity_type: z.string().nullable().optional(),
  entity_name: z.string().nullable().optional(),
  queued_at: z.string().nullable().optional(),
  started_at: z.string().nullable().optional(),
  progress: z.number().nullable().optional(),
  cancelable: z.boolean().nullable().optional(),
  reason: z.string(),
  user_name: z.string().nullable().optional(),
  parent_task_key: z.string().nullable().optional(),
  root_task_key: z.string().nullable().optional(),
  is_long: z.boolean(),
})
const pageSchema = z.object({
  vcenters: z.array(sourceSchema),
  items: z.array(taskSchema),
  next_cursor: z.string().nullable(),
})
type Source = z.infer<typeof sourceSchema>
type Task = z.infer<typeof taskSchema>
type Page = z.infer<typeof pageSchema>
const summaryLabels = { disabled: '無効', unavailable: '取得できません', partial: '一部のみ取得', ready: '正常' }
const parseSummary = (value: unknown) => summarySchema.parse(value)
const parsePage = (value: unknown) => pageSchema.parse(value)
const visibilityNote = '収集アカウントから参照できるタスクのみ表示します。'
const MAX_INDENT = 4

function Sources({ sources, withLink = false }: { sources: Source[]; withLink?: boolean }) {
  const { timeZone } = useTimeZone()
  if (!sources.length) return <p>対象の vCenter はありません。</p>
  return (
    <div className="table-scroll">
      <table className="table">
        <thead>
          <tr>
            <th>vCenter（接続元）</th><th>状態</th><th>最終取得</th>
            <th>実行中</th><th>待ち行列</th><th>長時間</th>
            {withLink && <th>操作</th>}
          </tr>
        </thead>
        <tbody>
          {sources.map((source) => (
            <tr key={source.vcenter_id}>
              <td>{source.vcenter_name}</td>
              <td>
                {observationLabels[source.status]}
                {isPreviousStatus(source.status) && source.running_count !== null ? '（前回値）' : ''}
                {source.truncated && <><br /><span className="hint">件数の上限のため {source.dropped_count} 件を省略</span></>}
              </td>
              <td>{source.last_success_at ? formatIsoInTimeZone(source.last_success_at, timeZone) : '未取得'}</td>
              <td>{source.running_count ?? '—'}</td>
              <td>{source.queued_count ?? '—'}</td>
              <td>{isPreviousStatus(source.status) ? '—' : source.long_count ?? '—'}</td>
              {withLink && (
                <td>
                  <a
                    href={buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, vcenterId: source.vcenter_id })}
                    aria-label={`${source.vcenter_name} の実行中のタスクをタイムラインで開く`}
                  >
                    タイムライン
                  </a>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** ダッシュボードの「実行中のタスク」。 */
export function RunningTaskSummary({ announceError = true }: {
  /** 失敗を読み上げるか。概要の上の帯が本体の失敗を知らせている間は偽（``AlarmFetchError``） */
  announceError?: boolean
} = {}) {
  const { data, error, loading, refreshing, lastSuccessAt, refresh } = useAlarmRequest('/api/tasks/running/summary', parseSummary)
  if (data?.status === 'disabled') {
    // 収集が無効なら表は出さず 1 行にする（Issue #542）。
    // 「無効」は前回の結果かもしれない。取り直しに失敗していれば、古い表示の注記と再試行を出す（失敗を隠さない）
    return (
      <section aria-label="実行中のタスク" className="collection-off">
        <p className="hint collection-off__text">実行中のタスク: 収集は無効です（サーバーの設定）。</p>
        {error && (
          <AlarmFetchError noun="実行中のタスク" hasData lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
        )}
      </section>
    )
  }
  return (
    <section aria-label="実行中のタスク">
      <h3>実行中のタスク</h3>
      <p className="hint">{visibilityNote}</p>
      {loading && <p>読み込み中…</p>}
      {error && (
        <AlarmFetchError noun="実行中のタスク" hasData={data !== null} lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
      )}
      {data && (
        <>
          <p>
            状態: {summaryLabels[data.status]}
            {(data.status === 'ready' || data.status === 'partial') && (
              <> ／ 実行中: {data.running_count} ／ 待ち行列: {data.queued_count} ／ 長時間: {data.long_count}</>
            )}
          </p>
          <p className="hint">合計は正常に取得できた接続元のみです。古い情報と取得失敗の前回値は含みません。</p>
          <Sources sources={data.vcenters} withLink />
        </>
      )}
    </section>
  )
}

type Row = { task: Task; depth: number; orphan: boolean }

/**
 * API はまとまりごとに返す。親の下に子が来る順に並べ直し、字下げの深さを付ける。
 * 親の索引は vCenter ごと（`vcenter_id` と `task_key`）に作るので、別の vCenter の同じキーは混ざらない。
 * `root_task_key` が欠けていても `parent_task_key` で親の下に付ける。
 */
function arrangeRows(tasks: Task[]): Row[] {
  const keys = new Set(tasks.map(taskId))
  const parentId = (task: Task) => (task.parent_task_key ? `${task.vcenter_id}:${task.parent_task_key}` : null)
  const children = new Map<string, Task[]>()
  const roots: Task[] = []
  for (const task of tasks) {
    const parent = parentId(task)
    if (parent && parent !== taskId(task) && keys.has(parent)) children.set(parent, [...(children.get(parent) ?? []), task])
    else roots.push(task)
  }
  const rows: Row[] = []
  const seen = new Set<string>()
  const walk = (task: Task, depth: number) => {
    if (seen.has(taskId(task))) return
    seen.add(taskId(task))
    const parent = parentId(task)
    rows.push({ task, depth, orphan: parent !== null && !keys.has(parent) })
    for (const child of children.get(taskId(task)) ?? []) walk(child, depth + 1)
  }
  for (const task of roots) walk(task, 0)
  // 親子の循環など、たどれなかったものも落とさない。
  for (const task of tasks) walk(task, 0)
  return rows
}


const withCursor = (params: URLSearchParams, cursor: string) => {
  const next = new URLSearchParams(params)
  next.set('cursor', cursor)
  return next
}

const taskId = (task: Task) => `${task.vcenter_id}:${task.task_key}`

/** タイムラインの「実行中のタスク」。表示期間に関係なく現在の状態を出す。 */
/** 続きのページの取得状態が 1 ページ目と同じか（状態と、前回値のときは最終取得の時刻）。 */
function sameObservations(first: Source[], next: Source[]): boolean {
  const key = (source: Source) =>
    `${source.status}|${isPreviousStatus(source.status) ? source.last_success_at ?? '' : ''}`
  const before = new Map(first.map((source) => [source.vcenter_id, key(source)]))
  return next.length === first.length && next.every((source) => before.get(source.vcenter_id) === key(source))
}

export function RunningTasks({ vcenterId, entityMoid, active, refreshRevision = 0, showingSaved = false, announceError = true }: {
  vcenterId: string
  entityMoid: string | null
  active: boolean
  refreshRevision?: number
  /** 保存したスナップショットの結果を開いているか。この欄は保存時点ではなく現在の状態。 */
  showingSaved?: boolean
  /** 失敗を読み上げるか。タイムラインの読み込みの失敗の帯が出ている間は偽（``AlarmFetchError``） */
  announceError?: boolean
}) {
  const { timeZone } = useTimeZone()
  const [extra, setExtra] = useState<Task[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [moreError, setMoreError] = useState(false)
  const [moreLoading, setMoreLoading] = useState(false)
  const [pageIdentity, setPageIdentity] = useState<{ path: string | null; data: Page | null; asOfMs: number } | null>(null)
  const request = useRef<AbortController | null>(null)
  const scope = useRef(0)
  const params = new URLSearchParams()
  if (vcenterId) params.set('vcenter_id', vcenterId)
  if (vcenterId && entityMoid) params.set('entity_moid', entityMoid)
  const path = active ? `/api/tasks/running?${params}` : null
  const { data, error, loading, refreshing, lastSuccessAt, refresh } = useAlarmRequest(path, parsePage, refreshRevision)
  useEffect(() => {
    const id = ++scope.current
    request.current?.abort()
    request.current = null
    Promise.resolve().then(() => {
      if (scope.current === id) {
        setExtra([])
        setCursor(data?.next_cursor ?? null)
        setMoreError(false)
        setMoreLoading(false)
        setPageIdentity({ path, data, asOfMs: Date.now() })
      }
    })
    return () => {
      scope.current = id + 1
      request.current?.abort()
    }
  }, [path, data, loading])

  // 経過の基準時刻（asOfMs）は、ページを受け取った直後に決まる。決まるまでは一覧を出さない
  // （出すと経過が一瞬「—」になる）。
  const pageCurrent = pageIdentity?.path === path && pageIdentity.data === data
  const visibleExtra = pageCurrent ? extra : []
  const visibleCursor = pageCurrent ? cursor : null
  const asOfMs = pageCurrent ? pageIdentity.asOfMs : null
  const sources = data?.vcenters ?? []
  const enabledSources = sources.filter(({ status }) => status !== 'disabled')
  const currentSources = sources.filter(({ status }) => status === 'ready')
  const sum = (pick: (source: Source) => number | null) => currentSources.reduce((total, source) => total + (pick(source) ?? 0), 0)
  const longCount = sum((source) => source.long_count)
  const taskCounts = currentSources.length > 0
    ? `実行中 ${sum((source) => source.running_count)} 件・待ち行列 ${sum((source) => source.queued_count)} 件`
    : '現在の件数を取得できません'
  const lastSuccess = enabledSources.reduce<string | null>((latest, { last_success_at: at }) =>
    at && (!latest || parseApiUtcInstantMs(at) > parseApiUtcInstantMs(latest)) ? at : latest, null)
  const acquisitionLabel = enabledSources.length > 1 ? '最終取得（最新）' : '最終取得'
  // 取り直しに失敗したら、閉じた見出しの行でも分かるよう「更新失敗」を足す（件数は前の結果のまま）
  const summary = error && !data ? '取得失敗' : !data ? '読み込み中…' : [
    sources.length > 0 && enabledSources.length === 0 ? '収集無効' : taskCounts,
    currentSources.length > 0 && currentSources.length < enabledSources.length ? '一部のみ取得' : null,
    lastSuccess ? `${acquisitionLabel} ${formatIsoInTimeZone(lastSuccess, timeZone)}` : null,
    error ? '更新失敗' : null,
  ].filter(Boolean).join('・')

  const loadMore = async () => {
    if (!visibleCursor || !path || request.current) return
    const controller = new AbortController()
    request.current = controller
    const id = scope.current
    setMoreLoading(true)
    try {
      const page = parsePage(await apiGet<unknown>(`/api/tasks/running?${withCursor(params, visibleCursor)}`, controller.signal))
      if (scope.current === id && data && !sameObservations(data.vcenters, page.vcenters)) {
        // 1 ページ目のあとに取得状態が変わった。続きの行を 1 ページ目の状態で表示すると、前回値の行が
        // 正常に見えたり、経過の基準がずれたりするので、最初のページから取り直す。
        refresh()
      } else if (scope.current === id) {
        setExtra((old) => [...old, ...page.items])
        setCursor(page.next_cursor)
      }
    } catch (e) {
      if (scope.current === id && !controller.signal.aborted) {
        // カーソルが受け付けられないときは、最初のページから取り直す。
        if (e instanceof ApiError && e.status === 422) refresh()
        else setMoreError(true)
      }
    } finally {
      if (request.current === controller) request.current = null
      if (scope.current === id) setMoreLoading(false)
    }
  }

  const merged = new Map<string, Task>()
  for (const task of [...(data?.items ?? []), ...visibleExtra]) if (!merged.has(taskId(task))) merged.set(taskId(task), task)
  const rows = arrangeRows([...merged.values()])
  const anyPrevious = sources.some((source) => isPreviousStatus(source.status) && source.running_count !== null)

  return (
    <details className="timeline-disclosure timeline-running-tasks">
      <summary>
        <strong>実行中のタスク</strong>{' '}
        {data && longCount > 0 && <span className="badge badge--critical">長時間 {longCount} 件</span>}{' '}
        <span className="timeline-disclosure__note">{showingSaved && '現在の状態（保存結果の時点ではありません）・'}{summary}</span>
      </summary>
      <section aria-label="実行中のタスク">
        <p className="hint">{visibilityNote}</p>
        <p className="hint">対象は直接指定された moid に限ります。</p>
        <p className="hint">完了したタスクは、イベント（task.*）として一覧に入ります。</p>
        {error && (
          <AlarmFetchError noun="実行中のタスク" hasData={data !== null} lastSuccessAt={lastSuccessAt} refreshing={refreshing} onRetry={refresh} announceError={announceError} />
        )}
        {data && pageCurrent && (
          <>
            <Sources sources={data.vcenters} />
            {anyPrevious && (
              <p className="hint">
                取得に失敗した、または古くなった vCenter の行は、最後に成功したときの前回値です。その後に終わったタスクが残っていることがあり、経過は最終取得の時点で数えています。
              </p>
            )}
            {rows.length === 0 ? (
              <p>現在表示できる実行中のタスクはありません。取得状態を確認してください。</p>
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>vCenter（接続元）</th><th>操作</th><th>対象</th><th>状態</th>
                      <th>開始</th><th>経過</th><th>進み具合</th><th>理由</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(({ task, depth, orphan }) => {
                      const source = data.vcenters.find((s) => s.vcenter_id === task.vcenter_id)
                      const previous = isPreviousStatus(source?.status)
                      const start = task.state === 'running' ? task.started_at : task.queued_at
                      const referenceMs = previous && source?.last_success_at
                        ? parseApiUtcInstantMs(source.last_success_at)
                        : asOfMs
                      const elapsed = start && referenceMs !== null
                        ? formatDurationMs(referenceMs - parseApiUtcInstantMs(start))
                        : '—'
                      const target = task.entity_moid
                        ? `${task.entity_name ?? task.entity_moid} (${task.entity_type ?? '不明'}, ${task.entity_moid})`
                        : '—'
                      const stateLabel = task.state === 'running' ? '実行中' : '待ち行列'
                      return (
                        <tr key={taskId(task)} data-depth={depth}>
                          <td>{source?.vcenter_name ?? task.vcenter_id}</td>
                          <td>
                            <span style={{ display: 'block', paddingInlineStart: `${Math.min(depth, MAX_INDENT) * 1.5}em` }}>
                              {depth > 0 && <><span aria-hidden="true">└ </span><span className="visually-hidden">子タスク: </span></>}{task.operation}
                              {orphan && <><br /><span className="hint">親のタスクは一覧にありません</span></>}
                            </span>
                          </td>
                          <td>{target}</td>
                          <td>{previous ? `${stateLabel}（前回値）` : stateLabel}</td>
                          <td>
                            {start ? formatIsoInTimeZone(start, timeZone) : '—'}
                            {task.state === 'queued' && <><br /><span className="hint">待ち始め</span></>}
                          </td>
                          <td>
                            {elapsed}
                            {previous && start && <><br /><span className="hint">最終取得の時点</span></>}
                            {!previous && task.is_long && <>{' '}<span className="badge badge--critical">長時間</span></>}
                          </td>
                          <td>{task.progress === null || task.progress === undefined ? '—' : `${task.progress}%`}</td>
                          <td>
                            {task.reason}
                            {task.user_name && <><br /><span className="hint">{task.user_name}</span></>}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {pageCurrent && moreError && <p>続きを取得できませんでした。</p>}
            {visibleCursor && (
              <button className="btn btn--gray" type="button" disabled={moreLoading} onClick={() => void loadMore()}>
                さらに表示
              </button>
            )}
          </>
        )}
      </section>
    </details>
  )
}
