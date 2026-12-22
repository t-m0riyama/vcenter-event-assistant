import { createContext, useCallback, useContext, useEffect, useEffectEvent, useId, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { addIncidentLinks, createIncident, INCIDENT_PAGE_SIZE, listIncidents, type IncidentLinkSource } from '../../api/incidents'
import type { IncidentLinkResult, IncidentList } from '../../api/schemas/incidents'
import { incidentHash } from '../../routing/incidentHash'
import { Pagination } from '../../components/Pagination'
import { ButtonWithDisabledReason } from '../../components/ButtonWithDisabledReason'
import { toErrorMessage } from '../../utils/errors'
import { createdLinkResults, formatAlertAndEvidenceResults, formatIncidentLinkResults, type EvidenceOutcome, type LinkEvidence } from './incidentLinkResults'
import './IncidentsPanel.css'

// 表示名はダイアログを開いた時点の証跡を示す。API の要求には元の ID と時刻を送る。
// 証跡はイベント・通知・ログ・スナップショット（IncidentLinkSource）。ログは Issue #548 で足した。
type LinkSource = IncidentLinkSource & { label?: string }

/**
 * 結果の行の名前。上の一覧と同じ番号を付け、同じ名前の候補（同じ障害パターンを 2 台で検知したときなど）を見分ける。
 */
function batchLabel(index: number, source: LinkSource) {
  return `${index + 1}. 「${source.label ?? '証跡'}」`
}

/** まとめて追加する証跡の 1 件（タイムラインの「裏付けとして追加する候補」）。 */
export type LinkBatchItem = { source: LinkSource; notice?: string; summary: string }

type LinkSelection = {
  source?: LinkSource
  /** 通知（`source` が alerts）と一緒に紐付ける発火時の材料。材料の行の無い通知では渡さない。 */
  evidence?: LinkEvidence
  /**
   * まとめて追加する証跡。1 件ずつ順に送り（API は 1 件のときと同じ）、それぞれの結果を出す。
   * 2 件目以降で失敗したら止め、残りは送らない（反映が分からない要求を同じ画面から再送させない）。
   */
  batch?: readonly LinkBatchItem[]
  /** まとめて追加を送り終えたら（成功・途中の失敗とも。1 件目で失敗したときは呼ばない）。呼び出し側の選択を空にする。 */
  onSubmitted?: () => void
  notice?: string
  /** 選んだ行の要約。ログの本文のように利用者の文字を含むときは、その部分を `<bdi>` で囲って渡す。 */
  selectionSummary?: ReactNode
  draftTitle?: string
  createOnly?: boolean
  /** 詳細に移った場合は true を返し、ダイアログの結果表示を省く。 */
  onCreated?: (id: string, openDetails: boolean) => boolean
}

const IncidentLinkContext = createContext<((selection: LinkSelection) => void) | null>(null)

/** 1 件でもインシデントに紐付いた（追加した、またはすでに紐付いていた）か。 */
function isLinked(results: readonly { result: string }[]) {
  return results.some(({ result }) => result === 'added' || result === 'already_linked')
}

/** 発火時の材料を既存のインシデントに紐付ける。失敗は投げずに理由を返す。 */
async function addEvidence(incidentId: string, snapshotId: string): Promise<EvidenceOutcome> {
  try {
    return { results: (await addIncidentLinks(incidentId, { kind: 'snapshots', ids: [snapshotId] })).results }
  } catch (err) {
    return { error: toErrorMessage(err) }
  }
}

/** インシデントの作成・追加が済んだことの知らせ。 */
export type IncidentLinked = { incidentId: string; source: LinkSource | undefined; created: boolean }

/** 行が再取得で消えても、開いた画面と送信結果はパネルに残す。 */
export function IncidentLinkDialogProvider({ active, className, hidden, onLinked, children }: {
  active: boolean
  className?: string
  hidden?: boolean
  /**
   * 作成・追加の送信が成功し、1 件でも紐付いた（added か already_linked）ときに呼ぶ（作成では `onCreated` より先）。
   * すべて見つからない・上限を超えたなどで 1 件も紐付かなかったときは呼ばない。
   */
  onLinked?: (link: IncidentLinked) => void
  children: ReactNode
}) {
  // 開いたときの onLinked を画面と一緒に持つ。送信の途中で調査が替わっても、開いたときの調査に結びつける。
  const [opened, setOpened] = useState<{ selection: LinkSelection; onLinked?: (link: IncidentLinked) => void } | null>(null)
  const latestOnLinked = useRef(onLinked)
  useLayoutEffect(() => {
    latestOnLinked.current = onLinked
  })
  const open = useCallback((selection: LinkSelection) => setOpened({ selection, onLinked: latestOnLinked.current }), [])
  return (
    <IncidentLinkContext.Provider value={open}>
      <div className={className} hidden={hidden}>{children}</div>
      {opened && <IncidentLinkDialog {...opened.selection} active={active} onLinked={opened.onLinked} onClose={() => setOpened(null)} />}
    </IncidentLinkContext.Provider>
  )
}

/** 選んだ証跡をまとめて追加するダイアログを開くボタン（タイムラインの裏付けの候補）。プロバイダの外では出さない。 */
export function IncidentLinkBatchButton({ batch, reason, sharedReasonId, onSubmitted, onCreated, children }: {
  batch: readonly LinkBatchItem[]
  onSubmitted?: () => void
  onCreated?: LinkSelection['onCreated']
  reason?: string
  sharedReasonId?: string
  children: ReactNode
}) {
  const open = useContext(IncidentLinkContext)
  if (!open) return null
  return (
    <ButtonWithDisabledReason type="button" className="btn btn--gray" reason={reason} sharedReasonId={sharedReasonId}
      onClick={() => open({ batch, onSubmitted, onCreated })}
    >
      {children}
    </ButtonWithDisabledReason>
  )
}

export function IncidentLinkButton({ compact = false, describedBy, disabledReason, disabledReasonId, ...selection }: LinkSelection & {
  compact?: boolean
  describedBy?: string
  disabledReason?: string
  disabledReasonId?: string
}) {
  const open = useContext(IncidentLinkContext)
  if (!open) return null
  const className = selection.createOnly && !selection.source
    ? 'btn btn--filled'
    : compact ? 'timeline-link incident-link-button--compact' : 'btn btn--gray incident-link-button'
  return (
    <ButtonWithDisabledReason
      type="button"
      className={className}
      aria-describedby={describedBy}
      reason={disabledReason}
      sharedReasonId={disabledReasonId}
      onClick={() => open(selection)}
    >
      {selection.createOnly ? 'インシデントを作る' : 'インシデントに追加'}
    </ButtonWithDisabledReason>
  )
}

function IncidentLinkDialog({
  active, source, evidence, batch, onSubmitted, notice, selectionSummary, draftTitle = '', createOnly = false, onClose, onCreated, onLinked,
}: LinkSelection & { active: boolean; onClose: () => void; onLinked?: (link: IncidentLinked) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const mounted = useRef(false)
  const wasHidden = useRef(false)
  const headingId = useId()
  const summaryId = useId()
  const [create, setCreate] = useState(createOnly)
  const [title, setTitle] = useState(draftTitle)
  const [selectedId, setSelectedId] = useState('')
  const [offset, setOffset] = useState(0)
  const [list, setList] = useState<IncidentList | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ id: string; message: string; details?: string[] } | null>(null)
  const hasSource = Boolean(source) || (batch?.length ?? 0) > 0

  useLayoutEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  // 非表示にした時点で送信中の操作だけを保持し、戻ったときに結果を出す。
  const closeIfIdle = useEffectEvent(() => { if (!busy) onClose() })
  useLayoutEffect(() => {
    if (!active) {
      wasHidden.current = true
      closeIfIdle()
    } else if (dialog.current && !dialog.current.open) {
      dialog.current.showModal()
    }
  }, [active])

  useEffect(() => {
    if (!active || create || done) return
    const controller = new AbortController()
    void listIncidents({ offset, signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setList(data) },
      (err: unknown) => { if (!controller.signal.aborted) setListError(toErrorMessage(err)) },
    )
    return () => controller.abort()
  }, [active, create, done, offset])

  const go = (next: number) => {
    setList(null)
    setListError(null)
    setSelectedId('')
    setOffset(next)
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || done || (create ? !title.trim() : !selectedId || !hasSource)) return
    setBusy(true)
    setError(null)
    try {
      if (batch && batch.length > 0) {
        await submitBatch(batch)
      } else if (create) {
        const links = source?.kind === 'snapshots' ? { snapshot_ids: source.ids }
          : source ? { [source.kind]: source.items } : {}
        const { incident, link_results } = await createIncident({
          title, ...links, ...(evidence?.linkable ? { snapshot_ids: [evidence.snapshotId] } : {}),
        })
        const results = createdLinkResults(link_results)
        if (isLinked(results)) onLinked?.({ incidentId: incident.id, source, created: true })
        if (!mounted.current) return
        if (onCreated?.(incident.id, !wasHidden.current)) {
          onClose()
          return
        }
        const message = source
          ? `インシデントを作成しました。${evidence
            ? formatAlertAndEvidenceResults(link_results.alerts, { results: link_results.snapshots })
            : formatIncidentLinkResults(results)}`
          : 'インシデントを作成しました。'
        setDone({ id: incident.id, message })
      } else if (source) {
        const { results } = await addIncidentLinks(selectedId, source)
        // 通知は届いているので、材料の失敗は投げずに結果へ書く。パネルが外れたら（結果を見せる先が無い）送らない
        const outcome = evidence?.linkable && mounted.current ? await addEvidence(selectedId, evidence.snapshotId) : {}
        if (isLinked([...results, ...(outcome.results ?? [])])) onLinked?.({ incidentId: selectedId, source, created: false })
        if (!mounted.current) return
        setDone({
          id: selectedId,
          message: evidence ? formatAlertAndEvidenceResults(results, outcome) : formatIncidentLinkResults(results),
        })
      }
    } catch (err) {
      if (mounted.current) setError(toErrorMessage(err))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  /** まとめて追加する。1 件目の失敗は 1 件のときと同じく入力を残して理由を出す（何も紐付いていない）。 */
  const submitBatch = async (items: readonly LinkBatchItem[]) => {
    let targetId = selectedId
    const details: string[] = []
    let failed = false
    let linked = 0
    for (const [index, { source: item }] of items.entries()) {
      // パネルが外れたら（ダイアログごと消えたら）残りは送らない。結果を見せる先が無く、送ったことを利用者が知れない。
      if (index > 0 && !mounted.current) return
      const label = batchLabel(index, item)
      try {
        let results: IncidentLinkResult[]
        const created = create && index === 0
        if (created) {
          const links = item.kind === 'snapshots' ? { snapshot_ids: item.ids } : { [item.kind]: item.items }
          const { incident, link_results } = await createIncident({ title, ...links })
          targetId = incident.id
          results = createdLinkResults(link_results)
        } else {
          results = (await addIncidentLinks(targetId, item)).results
        }
        if (isLinked(results)) {
          linked += 1
          onLinked?.({ incidentId: targetId, source: item, created })
        }
        details.push(`${label}: ${formatIncidentLinkResults(results)}`)
      } catch (err) {
        if (index === 0) throw err
        failed = true
        details.push(`${label}: 送信に失敗しました。${toErrorMessage(err)}`)
        items.slice(index + 1).forEach((rest, offset) => details.push(`${batchLabel(index + 1 + offset, rest.source)}: 送っていません`))
        break
      }
    }
    // 1 件目は届いたので、同じ候補を同じ画面からそのまま送り直させない（反映が分からない候補を含むときも）。
    onSubmitted?.()
    if (!mounted.current) return
    if (create && onCreated?.(targetId, !wasHidden.current)) {
      onClose()
      return
    }
    const count = items.length
    const message = [
      create ? 'インシデントを作成しました。' : '',
      linked === count ? `選んだ ${count} 件の候補は、すべてインシデントに紐付いています。`
        : linked > 0 ? `選んだ ${count} 件のうち ${linked} 件の候補がインシデントに紐付いています。`
          : `選んだ ${count} 件の候補は、どれもインシデントに紐付いていません。`,
      failed ? '途中で失敗したため、残りの候補は送っていません。' : '',
    ].join('')
    setDone({ id: targetId, message, details })
  }

  return active ? createPortal(
    <dialog
      ref={dialog}
      className="dialog incident-dialog"
      aria-labelledby={headingId}
      aria-describedby={selectionSummary || (batch && batch.length > 0) ? summaryId : undefined}
      onClose={(event) => {
        // ブラウザは 2 回目の Esc を取り消させずに閉じる。送信中なら出し直し、送り終えた結果を見せる（DiagnosticRunDialog と同じ）
        if (busy) event.currentTarget.showModal()
        else onClose()
      }}
      onCancel={(event) => { if (busy) event.preventDefault() }}
    >
      <form onSubmit={(event) => void submit(event)}>
        <header className="dialog__header">
          <h2 id={headingId} className="dialog__title">{createOnly ? 'インシデントを作る' : 'インシデントに追加'}</h2>
        </header>
        <div className="dialog__body incident-dialog__fields">
          {selectionSummary && <p className="hint incident-text" id={summaryId}>{selectionSummary}</p>}
          {batch && batch.length > 0 && (
            <ol className="hint incident-text incident-dialog__batch" id={summaryId}>
              {batch.map(({ summary }, index) => <li key={index}>{summary}</li>)}
            </ol>
          )}
          {done ? (
            <>
              <p role="status">{done.message}</p>
              {done.details && (
                <ul className="incident-dialog__batch">
                  {done.details.map((line, index) => <li key={index}>{line}</li>)}
                </ul>
              )}
              <a className="timeline-link" href={incidentHash(done.id)} onClick={onClose}>インシデントを開く</a>
            </>
          ) : (
            <>
              {notice && <p className="hint">{notice}</p>}
              {batch?.map((item, index) => item.notice && (
                <p key={index} className="hint">{batchLabel(index, item.source)}: {item.notice}</p>
              ))}
              {!createOnly && (
                <label>追加先
                  <select value={create ? 'new' : 'existing'} disabled={busy} onChange={(event) => {
                    setError(null)
                    setCreate(event.target.value === 'new')
                  }}>
                    <option value="existing">未解決のインシデント</option>
                    <option value="new">新しく作る</option>
                  </select>
                </label>
              )}
              {create ? (
                <label>件名
                  <input required maxLength={200} value={title} disabled={busy} onChange={(event) => setTitle(event.target.value)} />
                </label>
              ) : list ? (
                <>
                  <label>未解決のインシデント
                    <select required value={selectedId} disabled={busy || list.items.length === 0} onChange={(event) => setSelectedId(event.target.value)}>
                      <option value="">{list.total === 0 ? '未解決のインシデントはありません' : '選択してください'}</option>
                      {list.items.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
                    </select>
                  </label>
                  {list.total > INCIDENT_PAGE_SIZE && (
                    <Pagination position="top" total={list.total} start={offset + 1} end={offset + list.items.length}
                      canPrev={offset > 0} canNext={offset + INCIDENT_PAGE_SIZE < list.total}
                      onPrev={() => go(offset - INCIDENT_PAGE_SIZE)} onNext={() => go(offset + INCIDENT_PAGE_SIZE)} loading={busy} />
                  )}
                </>
              ) : listError ? <p className="error-banner" role="alert">{listError}</p> : <p className="hint">読み込み中…</p>}
              {error && <p className="error-banner" role="alert">{error}</p>}
            </>
          )}
        </div>
        <footer className="dialog__footer">
          <button type="button" className="btn btn--gray" disabled={busy} onClick={() => dialog.current?.close()}>{done ? '閉じる' : 'キャンセル'}</button>
          {!done && (
            <button type="submit" className="btn btn--filled" disabled={busy || (create ? !title.trim() : !list || !selectedId)}>
              {create ? '作成' : '追加'}
            </button>
          )}
        </footer>
      </form>
    </dialog>,
    document.body,
  ) : null
}
