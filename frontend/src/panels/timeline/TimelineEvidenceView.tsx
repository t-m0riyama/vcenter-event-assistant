import { useEffect, useRef, useState, type ReactNode } from 'react'
import { z } from 'zod'
import { ApiError, apiGet } from '../../api'
import { alertEvidenceViewSchema, type AlertEvidenceView, type IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { formatReportTime } from '../../datetime/formatReportTime'
import { carriedOverNote, formatStateValue } from '../entity/entityStates'

/** 節の中の値（今の値しか残らない 2 つ）。形の違う行は節ごと読めないことにする。 */
const sectionSchema = z.object({ status: z.literal('collected'), as_of: z.string(), data: z.unknown() })
const tasksSchema = z.object({
  items: z.array(z.object({
    operation: z.string(),
    state: z.string(),
    entity_moid: z.string().nullish(),
    entity_type: z.string().nullish(),
    entity_name: z.string().nullish(),
    queued_at: z.string().nullish(),
    started_at: z.string().nullish(),
    progress: z.number().nullish(),
  })),
})
const statesSchema = z.object({
  items: z.array(z.object({
    key: z.string(),
    key_label: z.string(),
    element: z.string().optional(),
    value: z.unknown(),
    // 集めた時点でも、読めなかったキーは前の値を持ち越している（対象の詳細の表と同じ）
    carried_over: z.boolean().optional().catch(false),
    verified_at: z.string().nullish(),
  })),
})

/** 実行中のタスクの表に一度に出す行の数。超えた分は押して出す。 */
export const TASK_ROW_LIMIT = 100

/**
 * スナップショットを開く頼み（一覧の行・インシデント・通知履歴から）。TimelinePanel の 1 つの入口で作り、開くたびに n を進める。
 * 閉じた材料の区画は、n が進んだら（どこから開き直しても）また出す。通知履歴から開いたときだけ、戻る先の通知の行の ID を持つ。
 */
export type SnapshotOpen = { id: string; n: number; alertId?: number }

/** ほかのタブ（インシデント・通知履歴）から TimelinePanel への開く頼み。nonce が変わるたびに開く。 */
export type SnapshotToOpen = { id: string; nonce: number; alertId?: number }

/** 読み込みの結果。missing は材料の行が無い（手動の保存など）、gone はスナップショットそのものが無い。 */
type Outcome = { view: AlertEvidenceView } | { error: 'missing' | 'gone' | 'failed' }
type Loaded = { key: string; outcome: Outcome; readAt: string }

const FAILURE_TEXT = {
  missing: 'このスナップショットには、発火時の材料の記録がありません。',
  gone: 'このスナップショットはもうありません（削除されたか、保存の期間を過ぎた可能性があります）。',
  failed: '発火時の材料を読み込めませんでした。通信かサーバーの失敗です。「読み直す」で読み直せます。',
} as const

/**
 * 発火時の材料（Issue #577 の PR F2b）。選んだスナップショットの材料を読み、報告書と同じ行と、集めた時点の
 * 実行中のタスク・対象の状態の表を出す。今の値として引き直さない。材料の行の無いスナップショット（手動の保存）は
 * 何も出さない（通知履歴から開いたときは、そうと書く）。区画の時刻は報告書の行と同じ書き方
 * （{@link formatReportTime}）にそろえる。チャット（LLM）には渡さない（この区画の中だけで使う）。
 */
export function TimelineEvidenceView({ snapshotId, item, label, timeZone, onClose, opened, fromAlertHistory = false }: {
  snapshotId: string | null
  /**
   * このスナップショットを開いた頼みの回数（{@link SnapshotOpen} の n）。開き直すたびに今の材料を読み直す（一覧の行は
   * 読み込んだときの状態のままなので、それだけでは収集が終わっても読み直さない）。
   */
  opened?: number
  /** 一覧の項目。一覧に無い（読み込む前・21 件目以降・ほかのタブから開いた）ときは undefined で、そのときは読んでみる。 */
  item: Pick<IncidentTimelineManualSnapshotListItem, 'capture_status' | 'evidence_saved'> | undefined
  /** どのスナップショットの材料か（見出しに添える）。条件を変えて一覧が変わっても、区画の持ち主が分かるように。 */
  label?: string
  timeZone: string
  /** 通知履歴から開いたか。開くたびに見出しへフォーカスを移し、材料の行が無いことも書く。 */
  fromAlertHistory?: boolean
  /** 区画を閉じる（「閉じる」・「通知履歴に戻る」）。 */
  onClose?: { label: string; run: () => void }
}) {
  const [reloads, setReloads] = useState(0)
  const wanted = snapshotId !== null && (fromAlertHistory || item === undefined || item.capture_status != null)
  // 一覧の収集の状態が進んだら・開き直したら・読み直しを押したら、読み直す
  const key = wanted
    ? [snapshotId, timeZone, item?.capture_status ?? '', String(item?.evidence_saved ?? ''), opened ?? '', reloads].join('\n')
    : null
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  useEffect(() => {
    if (key === null || snapshotId === null) return
    const controller = new AbortController()
    const query = new URLSearchParams({ time_zone: timeZone })
    const done = (outcome: Outcome) => {
      if (!controller.signal.aborted) setLoaded({ key, outcome, readAt: new Date().toISOString() })
    }
    apiGet<unknown>(`/api/incident-timeline/snapshots/manual/${encodeURIComponent(snapshotId)}/evidence?${query}`, controller.signal)
      .then((raw) => done({ view: alertEvidenceViewSchema.parse(raw) }))
      .catch((e: unknown) => {
        const notFound = e instanceof ApiError && e.status === 404
        done({ error: notFound ? (e.errorCode === 'snapshot_evidence_missing' ? 'missing' : 'gone') : 'failed' })
      })
    return () => controller.abort()
  }, [key, snapshotId, timeZone])

  const heading = useRef<HTMLHeadingElement>(null)
  const focusOpen = fromAlertHistory && snapshotId !== null ? opened : undefined
  useEffect(() => {
    if (focusOpen === undefined || !heading.current) return
    return focusAndKeepAtTop(heading.current)
  }, [focusOpen])

  const current = loaded !== null && loaded.key === key ? loaded : null
  const outcome = current?.outcome
  // 材料の行が無い（手動の保存など）ときは区画を出さない。通知履歴から開いたときは、無いことを書く
  if (key === null || (!fromAlertHistory && outcome && 'error' in outcome && outcome.error === 'missing')) return null
  const view = outcome && 'view' in outcome ? outcome.view : null
  // 一覧に無い（条件を変えた・21 件目以降）ときも持ち主が分かるよう、呼び名が無ければ発火の時刻を添える
  const owner = label ?? (view ? `発火 ${formatReportTime(view.fired_at, timeZone)}` : undefined)
  return (
    <section className="timeline-evidence" aria-labelledby="timeline-evidence-title" aria-busy={current === null}>
      <div className="timeline-evidence__head">
        <h4 id="timeline-evidence-title" ref={heading} tabIndex={-1} className="timeline-evidence__title">
          発火時の材料{owner ? `（${owner}）` : ''}
        </h4>
        <span className="timeline-evidence__read">
          {/* 読み込み中も同じボタンを残し（disabled にするとフォーカスが落ちるので aria-disabled と文言で示す）、押した後もフォーカスを保つ */}
          <button
            type="button"
            className="btn btn--gray"
            aria-disabled={current === null ? 'true' : undefined}
            onClick={() => { if (current !== null) setReloads((n) => n + 1) }}
          >
            {current === null ? '読み込み中…' : '読み直す'}
          </button>{' '}
          {current && <span className="hint">読んだ時刻 {formatReportTime(current.readAt, timeZone)}</span>}
        </span>
        {onClose && <button type="button" className="btn btn--gray" onClick={onClose.run}>{onClose.label}</button>}
      </div>
      {!outcome ? <p className="hint">読み込み中…</p> : !view ? <p className="hint">{FAILURE_TEXT[(outcome as { error: keyof typeof FAILURE_TEXT }).error]}</p> : (
        <>
          <ul className="timeline-evidence__lines">
            {view.lines.map((line, index) => <li key={index}>{withCodeSpans(line.replace(/^- /, ''))}</li>)}
          </ul>
          <TasksTable section={view.running_tasks} timeZone={timeZone} />
          <StatesTable section={view.entity_states} timeZone={timeZone} />
        </>
      )}
    </section>
  )
}

/**
 * 見出しへフォーカスを移し、下の材料の行と操作も見えるよう、画面の上（固定のタブと調査の見出しの下）へ出す。区画は
 * タイムラインの下の方にあり、開いた後に上の欄が読み込まれて押し流されるので、利用者が何か操作するまではその位置を保つ。
 */
function focusAndKeepAtTop(heading: HTMLElement): () => void {
  const place = () => {
    // 固定の見出しの高さは scroll-margin-top と同じ。端数のずれは見逃す
    const covered = parseFloat(getComputedStyle(heading).scrollMarginTop) || 0
    if (Math.abs(heading.getBoundingClientRect().top - covered) > 1) heading.scrollIntoView?.({ block: 'start' })
  }
  heading.focus({ preventScroll: true })
  place()
  if (typeof ResizeObserver === 'undefined') return () => {}
  const observer = new ResizeObserver(() => {
    if (document.activeElement !== heading) return stop()
    place()
  })
  const events = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const
  const stop = () => {
    observer.disconnect()
    for (const type of events) document.removeEventListener(type, stop)
  }
  observer.observe(document.body)
  for (const type of events) document.addEventListener(type, stop, { passive: true })
  return stop
}

/** 集めた節だけを読む。集めていない・無い節は null、集めたのに形が違う節は 'unreadable'。 */
function readSection<T>(section: unknown, schema: z.ZodType<T>): { asOf: string; data: T } | 'unreadable' | null {
  if (!section || typeof section !== 'object' || (section as { status?: unknown }).status !== 'collected') return null
  const outer = sectionSchema.safeParse(section)
  const inner = outer.success ? schema.safeParse(outer.data.data) : null
  return outer.success && inner?.success ? { asOf: outer.data.as_of, data: inner.data } : 'unreadable'
}

function caption(title: string, asOf: string, timeZone: string) {
  return `${title}（${formatReportTime(asOf, timeZone)} の値。今の値ではありません）`
}

function Unreadable({ title }: { title: string }) {
  return <p className="hint">{title}は、形式が想定と違うため表にできませんでした。</p>
}

function TasksTable({ section, timeZone }: { section: unknown; timeZone: string }) {
  const [showAll, setShowAll] = useState(false)
  // 「ほか N 件を表示」を押したら、ボタンが消えるので、新しく出た最初の行へフォーカスを移す
  const firstMore = useRef<HTMLTableRowElement>(null)
  const moved = useRef(false)
  useEffect(() => {
    if (!showAll || moved.current) return
    moved.current = true
    firstMore.current?.focus()
  }, [showAll])
  const read = readSection(section, tasksSchema)
  const title = '発火時の実行中のタスク'
  if (read === null) return null
  if (read === 'unreadable') return <Unreadable title={title} />
  if (read.data.items.length === 0) return null
  const rest = showAll ? 0 : Math.max(0, read.data.items.length - TASK_ROW_LIMIT)
  const shown = rest > 0 ? read.data.items.slice(0, TASK_ROW_LIMIT) : read.data.items
  return (
    <>
      <div className="table-scroll">
        <table className="table">
          <caption>{caption(title, read.asOf, timeZone)}</caption>
          <thead><tr><th>操作</th><th>対象</th><th>状態</th><th>開始</th><th>進み具合</th></tr></thead>
          <tbody>
            {shown.map((task, index) => {
              const start = task.state === 'running' ? task.started_at : task.queued_at
              return (
                <tr key={index} {...(showAll && index === TASK_ROW_LIMIT ? { ref: firstMore, tabIndex: -1 } : {})}>
                  <td>{task.operation}</td>
                  <td>{task.entity_moid ? `${task.entity_name ?? task.entity_moid} (${task.entity_type ?? '不明'}, ${task.entity_moid})` : '—'}</td>
                  <td>{task.state === 'running' ? '実行中' : task.state === 'queued' ? '待ち行列' : task.state}</td>
                  <td>{start ? formatReportTime(start, timeZone) : '—'}</td>
                  <td>{task.progress == null ? '—' : `${task.progress}%`}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {rest > 0 && (
        <button type="button" className="btn btn--gray" onClick={() => setShowAll(true)}>ほか {rest} 件を表示</button>
      )}
    </>
  )
}

function StatesTable({ section, timeZone }: { section: unknown; timeZone: string }) {
  const read = readSection(section, statesSchema)
  const title = '発火時の対象の状態'
  if (read === null) return null
  if (read === 'unreadable') return <Unreadable title={title} />
  if (read.data.items.length === 0) return null
  // 期限までの日数などは、今ではなく集めた時点から数える
  const asOfMs = parseApiUtcInstantMs(read.asOf)
  return (
    <div className="table-scroll">
      <table className="table">
        <caption>{caption(title, read.asOf, timeZone)}</caption>
        <tbody>
          {read.data.items.map((state, index) => (
            <tr key={index}>
              <th scope="row">{state.key_label}{state.element ? ` ${state.element}` : ''}</th>
              <td>
                {formatStateValue(state.key, state.value, timeZone, asOfMs, formatReportTime)}
                {state.carried_over && state.verified_at && (
                  <span className="hint entity-states__carried">{carriedOverNote(state.verified_at, timeZone, formatReportTime)}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/**
 * 報告書の行のコードスパン（`` `x` ``、中に ` があれば区切りを伸ばす）を <code> にする。文字列は要素の中身として
 * 渡すだけで、HTML としては読まない。閉じの無い区切りはそのまま文字として出す。
 */
function withCodeSpans(line: string): ReactNode[] {
  const parts: ReactNode[] = []
  let text = ''
  let index = 0
  while (index < line.length) {
    if (line[index] !== '`') {
      text += line[index]
      index += 1
      continue
    }
    let end = index
    while (line[end] === '`') end += 1
    const fence = line.slice(index, end)
    let close = line.indexOf(fence, end)
    while (close !== -1 && (line[close - 1] === '`' || line[close + fence.length] === '`')) close = line.indexOf(fence, close + 1)
    if (close === -1) {
      text += fence
      index = end
      continue
    }
    if (text) parts.push(text)
    text = ''
    const inner = line.slice(end, close)
    const trimmed = inner.length > 2 && inner.startsWith(' ') && inner.endsWith(' ') ? inner.slice(1, -1) : inner
    parts.push(<code key={parts.length}>{trimmed}</code>)
    index = close + fence.length
  }
  if (text) parts.push(text)
  return parts
}
