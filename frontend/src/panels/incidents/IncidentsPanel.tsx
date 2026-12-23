import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type Ref } from 'react'
import { ApiError } from '../../api'
import { getIncident, INCIDENT_PAGE_SIZE, listIncidents } from '../../api/incidents'
import type { IncidentDetail, IncidentList, IncidentStatus } from '../../api/schemas/incidents'
import { useAuth } from '../../auth/useAuth'
import { SeverityBadge } from '../../components/badges'
import type { ConfirmOptions } from '../../components/ConfirmDialog'
import { ListState } from '../../components/ListState'
import { Pagination } from '../../components/Pagination'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useListLoad, type ListQuery } from '../../hooks/useListLoad'
import { incidentHash, incidentIdFromHash, replaceIncidentHash } from '../../routing/incidentHash'
import { parseAppHash } from '../../routing/appHashRouting'
import { anySignal, timeoutSignal } from '../../utils/abortSignals'
import { toErrorMessage } from '../../utils/errors'
import { IncidentDetails, type IncidentDraftHandle } from './IncidentDetails'
import { keepEditedFields } from './incidentDetailRefresh'
import { IncidentLinkButton, IncidentLinkDialogProvider } from './IncidentLinkDialog'
import { INCIDENT_STATUS_BADGES, INCIDENT_STATUS_LABELS } from './incidentLabels'
import './IncidentsPanel.css'

type DetailExit = 'deleted' | 'missing'

/** 表示中の詳細を裏で読み直す要求を待つ時間。 */
const REFRESH_TIMEOUT_MS = 30_000

const STATUSES = ['open', 'monitoring', 'resolved'] as const
type StatusFilter = IncidentStatus | 'unresolved' | 'all'

const DISCARD_DRAFT_CONFIRM: ConfirmOptions = {
  title: '入力の破棄',
  message: (
    <>
      <p>保存していない入力を破棄して、一覧に戻りますか？</p>
      <p>破棄した入力は元に戻せません。</p>
    </>
  ),
  confirmLabel: '破棄して戻る',
  danger: true,
}

export type IncidentsPanelHandle = { showList: () => void }

export function IncidentsPanel({ active, canRunDiagnostics, ref, onOpenSnapshot, onSummarize }: {
  active: boolean
  canRunDiagnostics: boolean
  ref?: Ref<IncidentsPanelHandle>
  onOpenSnapshot: (id: string) => void
  onSummarize?: (incident: IncidentDetail) => void
}) {
  const [id, setId] = useState(() => incidentIdFromHash(window.location.hash))
  // 履歴で表示する詳細が変わっても、診断のダイアログを開いている詳細は保持する。
  const [diagnosticIds, setDiagnosticIds] = useState<string[]>([])
  const detailIds = [...new Set([id, ...diagnosticIds])].filter((value) => value !== null)
  const [missing, setMissing] = useState(false)
  const draftRef = useRef<IncidentDraftHandle>(null)
  /** 破棄の確認を開いたときの詳細。ブラウザの戻るなどで別の画面へ移ったら、確認を取りやめにする */
  const [confirmingId, setConfirmingId] = useState<string | null>(null)
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active && (confirmingId === null || confirmingId === id))
  const [wasActive, setWasActive] = useState(active)
  if (wasActive !== active) {
    setWasActive(active)
    if (!active) setMissing(false)
  }

  useEffect(() => {
    const readHash = (event: HashChangeEvent) => {
      // 短時間に移動が続いたときは、現在の URL に対応する変更だけを反映する。
      if (event.newURL && event.newURL !== window.location.href) return
      if (parseAppHash(window.location.hash).tab !== 'incidents') {
        setMissing(false)
        return
      }
      const nextId = incidentIdFromHash(window.location.hash)
      setId(nextId)
      if (nextId !== null) setMissing(false)
    }
    window.addEventListener('hashchange', readHash)
    return () => window.removeEventListener('hashchange', readHash)
  }, [])

  useLayoutEffect(() => {
    if (active && parseAppHash(window.location.hash).tab === 'incidents') replaceIncidentHash(id)
  }, [active, id])

  const back = useCallback(async (exit?: DetailExit) => {
    const showing = () => parseAppHash(window.location.hash).tab === 'incidents' && id === incidentIdFromHash(window.location.hash)
    if (!active || !showing()) return
    if (!exit && draftRef.current?.hasDraft()) {
      setConfirmingId(id)
      const ok = await confirm(DISCARD_DRAFT_CONFIRM)
      setConfirmingId(null)
      if (!ok) return
      // 確認のあいだにブラウザの戻るなどで別の画面へ移っていたら、何もしない
      if (!showing()) return
    }
    setMissing(exit === 'missing')
    setId(null)
    if (exit) {
      setDiagnosticIds((current) => current.filter((detailId) => detailId !== id))
      replaceIncidentHash(null)
    } else window.location.hash = incidentHash(null)
  }, [active, confirm, id])

  useImperativeHandle(ref, () => ({ showList: () => void back() }), [back])

  const open = (nextId: string) => {
    setMissing(false)
    setId(nextId)
    window.location.hash = incidentHash(nextId)
  }

  return (
    <section className="panel incidents-panel">
      {missing && <p className="error-banner" role="alert">インシデントが見つかりません</p>}
      <IncidentLinkDialogProvider active={active && id === null} hidden={id !== null}>
        <IncidentListView active={active && id === null} onOpen={open} onFilter={() => setMissing(false)} />
      </IncidentLinkDialogProvider>
      {detailIds.map((detailId) => (
        <div key={detailId} hidden={!active || detailId !== id}>
          <IncidentDetailView ref={detailId === id ? draftRef : null} id={detailId} active={active && detailId === id}
            canRunDiagnostics={canRunDiagnostics} onBack={back} onOpenSnapshot={onOpenSnapshot} onSummarize={onSummarize}
            onDiagnosticDialog={(open) => setDiagnosticIds((ids) =>
              open ? [...ids, detailId] : ids.filter((openedId) => openedId !== detailId)
            )} />
        </div>
      ))}
      {confirmDialog}
    </section>
  )
}

function IncidentListView({ active, onOpen, onFilter }: {
  active: boolean
  onOpen: (id: string) => void
  onFilter: () => void
}) {
  const { timeZone } = useTimeZone()
  const canWrite = useAuth().hasRole('operator')
  const [filter, setFilter] = useState<StatusFilter>('unresolved')
  const [draft, setDraft] = useState('')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [items, setItems] = useState<IncidentList['items']>([])
  const [total, setTotal] = useState(0)

  // 一覧を表示していない間（別のタブ・詳細）は取得しない。戻ったら取り直し、詳細での変更を反映する
  const listQuery = useMemo((): ListQuery<IncidentList> => {
    if (!active) return null
    const statuses = filter === 'unresolved' ? undefined : filter === 'all' ? STATUSES : [filter]
    return {
      key: JSON.stringify([filter, query, offset]),
      fetch: (signal) => listIncidents({ statuses, query, offset, signal }),
    }
  }, [active, filter, query, offset])
  const listLoad = useListLoad(listQuery, {
    onData: (data) => {
      // 件数が減って今のページが範囲の外になったら、残っている最後のページに戻す（ページが必ず変わるので取り直しになる）
      const lastOffset = Math.max(0, Math.ceil(data.total / INCIDENT_PAGE_SIZE) - 1) * INCIDENT_PAGE_SIZE
      if (offset > lastOffset) {
        setOffset(lastOffset)
        return true
      }
      setItems(data.items)
      setTotal(data.total)
    },
    onClear: () => {
      setItems([])
      setTotal(0)
    },
  })
  const { status, load } = listLoad
  const loading = status === 'loading'

  const changePage = (next: number) => setOffset(next)

  return (
    <>
      <h2>インシデント</h2>
      <form className="toolbar" onSubmit={(event) => {
        event.preventDefault()
        onFilter()
        const next = draft.trim()
        if (query !== next || offset !== 0) changePage(0)
        setQuery(next)
      }}>
        <label>状態
          <select value={filter} onChange={(event) => {
            onFilter()
            changePage(0)
            setFilter(event.target.value as StatusFilter)
          }}>
            <option value="unresolved">未解決</option>
            {STATUSES.map((status) => <option key={status} value={status}>{INCIDENT_STATUS_LABELS[status]}</option>)}
            <option value="all">すべて</option>
          </select>
        </label>
        <label>件名
          <input type="search" value={draft} onChange={(event) => setDraft(event.target.value)} />
        </label>
        <button type="submit" className="btn btn--gray">検索</button>
        {canWrite && (
          <IncidentLinkButton createOnly onCreated={(nextId, openDetails) => {
            if (openDetails && window.location.hash === incidentHash(null)) {
              onOpen(nextId)
              return true
            }
            // 送信中に一覧を離れたとき（詳細は開かない）。離れたままなら戻ったときに取り直すので何もしない。
            // もう戻っていたら、戻ったときの取得は作成の前に始まっているので、合流せずに表示を残したまま取り直す
            void load({ background: true, force: true })
            return false
          }} />
        )}
      </form>
      <ListState list={listLoad} noun="インシデント" hasRows={items.length > 0} timeZone={timeZone} empty="条件に一致するインシデントはありません">
        <div className="table-container table-scroll">
          <table className="table">
            <thead><tr>
              <th>件名</th><th>状態</th><th>重大度</th><th>担当</th><th>開始時刻</th><th>最終更新</th><th>紐付け</th>
            </tr></thead>
            <tbody>{items.map((item) => (
              <tr key={item.id}>
                <td><a className="incident-list-title" href={incidentHash(item.id)} onClick={(event) => {
                  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  onOpen(item.id)
                }}>{item.title}</a></td>
                <td><span className={INCIDENT_STATUS_BADGES[item.status]}>{INCIDENT_STATUS_LABELS[item.status]}</span></td>
                <td><SeverityBadge severity={item.level} /></td>
                <td>{item.assignee || '—'}</td>
                <td>{item.started_at ? formatIsoInTimeZone(item.started_at, timeZone) : '—'}</td>
                <td>{formatIsoInTimeZone(item.updated_at, timeZone)}</td>
                <td><LinkCounts counts={[['イベント', item.event_count], ['通知', item.alert_count], ['ログ', item.log_count], ['スナップショット', item.snapshot_count]]} /></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <Pagination position="bottom" total={total} start={offset + 1} end={offset + items.length}
          canPrev={offset > 0} canNext={offset + INCIDENT_PAGE_SIZE < total}
          onPrev={() => changePage(offset - INCIDENT_PAGE_SIZE)} onNext={() => changePage(offset + INCIDENT_PAGE_SIZE)}
          loading={loading} totalUnknown={status === 'error'} />
      </ListState>
    </>
  )
}

/** 紐付けの件数。種類ごとの「名前 件数」の途中では折り返さず、区切りの間でだけ折り返す。 */
function LinkCounts({ counts }: { counts: readonly (readonly [string, number])[] }) {
  return counts.map(([label, count], index) => (
    <span key={label}>
      <span className="incident-link-count">{label} {count}{index < counts.length - 1 && ' /'}</span>
      {index < counts.length - 1 && ' '}
    </span>
  ))
}

function IncidentDetailView({ ref, id, active, canRunDiagnostics, onBack, onOpenSnapshot, onSummarize, onDiagnosticDialog }: {
  ref: Ref<IncidentDraftHandle>
  id: string
  active: boolean
  canRunDiagnostics: boolean
  onBack: (exit?: DetailExit) => void
  onOpenSnapshot: (id: string) => void
  onSummarize?: (incident: IncidentDetail) => void
  onDiagnosticDialog: (open: boolean) => void
}) {
  const [detail, setDetail] = useState<IncidentDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [exit, setExit] = useState<DetailExit | null>(null)
  const draftRef = useRef<IncidentDraftHandle>(null)
  /** 書き込みの始めと終わりに進める。タブに戻ったときの読み直しは、始めたときと違えば応答を捨てる。 */
  const writeGeneration = useRef(0)
  const wasActive = useRef(active)
  const hasDetail = detail !== null
  useImperativeHandle(ref, () => ({ hasDraft: () => draftRef.current?.hasDraft() ?? false }), [])

  /**
   * 表示中の詳細を、操作を止めずに裏で読み直す。読めなければ表示中の内容を残して false を返す（後の読み直し・書き込み・
   * 画面の移動で捨てた応答は、失敗としない）。
   */
  const refreshing = useRef<AbortController | null>(null)
  const refresh = useCallback(async (): Promise<boolean> => {
    refreshing.current?.abort()
    const controller = new AbortController()
    refreshing.current = controller
    const generation = writeGeneration.current
    // 読み直しのあいだに保存・メモ・解除が始まったか終わったなら、この応答は書き込みより古いかもしれないので捨てる。
    const discarded = () => controller.signal.aborted || writeGeneration.current !== generation
    try {
      const data = await getIncident(id, anySignal([controller.signal, timeoutSignal(REFRESH_TIMEOUT_MS)]))
      if (!discarded()) setDetail((current) => current && draftRef.current?.hasDraft() ? keepEditedFields(current, data) : data)
    } catch (err) {
      if (discarded()) return true
      if (!(err instanceof ApiError) || err.status !== 404) return false
      setExit('missing')
    }
    return true
  }, [id])

  // 詳細はタブを離れても残すので、ほかのタブで紐付けを足しても古いままになる。タブに戻ったら読み直す。
  useEffect(() => {
    const returned = active && !wasActive.current
    wasActive.current = active
    if (returned && hasDetail) void refresh()
    return () => refreshing.current?.abort()
  }, [active, hasDetail, refresh])

  useEffect(() => {
    if (!active || detail || error || exit) return
    const controller = new AbortController()
    void getIncident(id, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setDetail(data) },
      (err: unknown) => {
        if (controller.signal.aborted) return
        if (err instanceof ApiError && err.status === 404) setExit('missing')
        else setError(toErrorMessage(err))
      },
    )
    return () => controller.abort()
  }, [active, detail, error, exit, id])

  useEffect(() => {
    if (active && exit) onBack(exit)
  }, [active, exit, onBack])

  return (
    <>
      <button type="button" className="btn btn--gray" onClick={() => onBack()}>一覧に戻る</button>
      {detail ? (
        <IncidentDetails
          ref={draftRef}
          incident={detail}
          active={active}
          canRunDiagnostics={canRunDiagnostics}
          onDiagnosticDialog={onDiagnosticDialog}
          onChange={setDetail}
          onRefresh={refresh}
          onWrite={() => { writeGeneration.current += 1 }}
          onDeleted={() => setExit('deleted')}
          onMissing={() => setExit('missing')}
          onOpenSnapshot={onOpenSnapshot}
          onSummarize={onSummarize}
        />
      ) : error ? (
        <>
          <p className="error-banner" role="alert">{error}</p>
          <button type="button" className="btn btn--gray" onClick={() => setError(null)}>再読み込み</button>
        </>
      ) : <p className="hint" role="status">読み込み中…</p>}
    </>
  )
}
