import { useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../../api'
import {
  deleteIncidentLlmText, INCIDENT_LLM_OLD_SERVER, incidentLlmReadErrorMessage, incidentLlmReadSignal, listIncidentLlmTexts,
} from '../../api/incidentLlmTexts'
import type { IncidentDetail } from '../../api/schemas/incidents'
import type { IncidentLlmEvidence, IncidentLlmText, IncidentLlmTextSummary } from '../../api/schemas/incidentLlmTexts'
import type { ConfirmOptions } from '../../components/ConfirmDialog'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useListLoad } from '../../hooks/useListLoad'
import { toErrorMessage } from '../../utils/errors'
import type { LlmSectionKey } from '../timeline/LlmResult'
import { incidentRowOfEvidence } from './incidentEvidence'
import { INCIDENT_LLM_KIND_LABELS } from './incidentLabels'
import { llmSectionText } from './llmCopy'
import { incidentRowId, revealIncidentRow } from './revealIncidentRow'
import { SavedLlmTextRow } from './SavedLlmTextRow'

const EVIDENCE_HINT =
  '根拠のリンクは、この画面の紐付けた行へ移ります。紐付けた行でない根拠は、タイムラインをその時刻の前後で開きます（今のタイムラインの期間と条件を置き換えます）。'

const isIncidentMissing = (error: unknown) =>
  error instanceof ApiError && error.status === 404 && error.detail === 'Incident not found'

function deleteConfirm(name: string): ConfirmOptions {
  return {
    title: '保存した要約の削除',
    message: (
      <>
        <p>この文を削除しますか？</p>
        <p className="incident-text">{name}</p>
        <p>文と根拠が消え、ほかの利用者も、チャットのタブの「保存した要約」からも読めなくなります。経過や要約欄に写した文は残ります。この操作は元に戻せません。</p>
      </>
    ),
    confirmLabel: '削除する',
    danger: true,
  }
}

export type LlmCopyTarget = 'summary' | 'entry'

/** 一覧の表示中の分。`unsupported` は、経路の無い古いサーバー（404）。 */
type Loaded = { items: IncidentLlmTextSummary[]; unsupported: boolean }
const EMPTY: Loaded = { items: [], unsupported: false }

/**
 * インシデントの詳細の「保存した要約」（Issue #555 の PR F2a）。LLM が作って保存した文を新しい順に出す。viewer も読める。
 *
 * 出す・出さないと読み直しの規則は、チャットのタブの一覧（SavedLlmTexts）と同じ（計画書 7.2）。機能の設定と LLM の設定は
 * 見ず、保存済みの行があれば出す。一度出した区画は、削除や読み直しで 0 件になっても残す。
 */
export function IncidentLlmTexts({ incident, active, canDelete, timeZone, revision, busy, onCopy, onReload, onMissing }: {
  incident: IncidentDetail
  active: boolean
  canDelete: boolean
  timeZone: string
  /** 変わったら一覧を読み直す（写す元の文が消えていたとき）。 */
  revision: number
  /** 詳細の書き込みの間は、写す操作を止める。 */
  busy: boolean
  /** 区画の文を要約欄か経過の入力欄へ入れる（operator 以上。出さないときは undefined）。 */
  onCopy?: (target: LlmCopyTarget, source: { textId: number; name: string }, body: string) => void
  /** 「一覧を読み直す」で、根拠の行を照らし合わせる詳細も裏で読み直す。読めなければ false。 */
  onReload: () => Promise<boolean>
  onMissing: () => void
}) {
  const baseId = useId()
  const headingId = `${baseId}-heading`
  const toggleId = (id: number) => `${baseId}-toggle-${id}`
  const deleteId = (id: number) => `${baseId}-delete-${id}`
  const { confirm, dialog } = useConfirmDialog(active)
  const [loaded, setLoaded] = useState<Loaded>(EMPTY)
  const { items } = loaded
  const [announce, setAnnounce] = useState('')
  const [deleting, setDeleting] = useState<number | null>(null)
  const [incidentFailed, setIncidentFailed] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  /** 「一覧を読み直す」を押した。次の取得が受け取り、読めたら知らせる。 */
  const announceReload = useRef(false)
  /** 消した行の操作にフォーカスがあったときに、移す先の要素の ID。 */
  const focusNext = useRef<string | null>(null)
  useEffect(() => {
    if (focusNext.current === null) return
    const id = focusNext.current
    focusNext.current = null
    document.getElementById(id)?.focus()
  }, [items])

  const list = useListLoad<Loaded & { announce: boolean }>(
    active
      ? {
          key: `${incident.id}:${revision}`,
          fetch: async (signal) => {
            const announce = announceReload.current
            announceReload.current = false
            try {
              return { items: await listIncidentLlmTexts(incident.id, incidentLlmReadSignal(signal)), unsupported: false, announce }
            } catch (err) {
              if (signal.aborted) throw err
              if (isIncidentMissing(err)) onMissing()
              else if (err instanceof ApiError && err.status === 404) return { items: [], unsupported: true, announce: false }
              throw new Error(incidentLlmReadErrorMessage(err), { cause: err })
            }
          },
        }
      : null,
    {
      onData: ({ announce: tell, ...data }) => {
        setLoaded(data)
        if (tell) setAnnounce(`一覧を読み直しました（${data.items.length} 件）。`)
      },
      onClear: () => setLoaded(EMPTY),
    },
  )
  const reloading = list.retrying || list.status === 'loading'

  const nameOf = (item: IncidentLlmTextSummary) =>
    `${INCIDENT_LLM_KIND_LABELS[item.kind]}・生成 ${formatIsoInTimeZone(item.generated_at, timeZone)}（${item.generated_by}）`

  const remove = async (item: IncidentLlmTextSummary) => {
    if (deleting !== null || !(await confirm(deleteConfirm(nameOf(item))))) return
    setDeleting(item.id)
    setDeleteError(null)
    setAnnounce('')
    let message = '保存した要約を削除しました。'
    try {
      await deleteIncidentLlmText(incident.id, item.id)
    } catch (err) {
      if (isIncidentMissing(err)) {
        onMissing()
        return
      }
      if (!(err instanceof ApiError) || err.status !== 404) {
        setDeleting(null)
        setDeleteError(toErrorMessage(err))
        // 応答が届かなかっただけで消えていることがあるので、一覧で確かめられるようにする。
        void list.load({ background: true, force: true })
        return
      }
      message = 'すでに削除されていました。'
    }
    // 待つ間にほかの操作へ移っていたら、フォーカスを動かさない。
    const focused = document.activeElement
    if (focused === null || focused === document.body || focused.id === deleteId(item.id)) {
      const index = items.findIndex(({ id }) => id === item.id)
      const next = items[index + 1] ?? items[index - 1]
      focusNext.current = next ? toggleId(next.id) : headingId
    }
    setDeleting(null)
    setAnnounce(message)
    setLoaded((current) => ({ ...current, items: current.items.filter(({ id }) => id !== item.id) }))
    // 消す前に始まった読み直しの応答で、消した行を戻さない。
    void list.load({ background: true, force: true })
  }

  const renderEvidence = (item: IncidentLlmEvidence) => {
    const row = incidentRowOfEvidence(incident, item)
    if (row === undefined) return undefined
    const label = item.label || item.id
    if (row === null) return <span>{label}（紐付けを外した行）</span>
    return (
      <button type="button" className="timeline-link incident-link-button--compact" aria-label={`根拠 ${label} の行へ移る`}
        onClick={() => revealIncidentRow(incidentRowId(incident.id, row.kind, row.id))}>{label}</button>
    )
  }

  const sectionActions = onCopy && ((key: LlmSectionKey, label: string, text: IncidentLlmText) => (
    <div className="saved-llm-texts__actions">
      {([['summary', '要約欄へ入れる'], ['entry', '経過の入力欄へ入れる']] as const).map(([target, action]) => (
        <button key={target} type="button" className="btn btn--gray" aria-label={`${label}を${action}`}
          aria-disabled={busy ? 'true' : undefined}
          onClick={() => {
            if (!busy) onCopy(target, { textId: text.id, name: nameOf(text) }, llmSectionText(text, key, label))
          }}>{action}</button>
      ))}
    </div>
  ))

  const [shown, setShown] = useState(false)
  if (!shown && (items.length > 0 || list.status === 'error')) setShown(true)
  if (!shown) return null

  return (
    <section className="incident-llm-texts" aria-labelledby={headingId}>
      <div className="saved-llm-texts__header">
        <h3 id={headingId} tabIndex={-1}>保存した要約</h3>
        <button
          type="button"
          className="btn btn--gray"
          aria-disabled={reloading ? 'true' : undefined}
          onClick={() => {
            if (reloading) return
            announceReload.current = true
            setAnnounce('')
            setIncidentFailed(false)
            void onReload().then((ok) => { if (!ok) setIncidentFailed(true) })
            void list.retry()
          }}
        >
          {reloading ? '一覧を読み込み中…' : '一覧を読み直す'}
        </button>
      </div>
      <p className="hint">タイムラインの「LLM で要約」で作り、サーバーに保存した文です。</p>
      {deleteError !== null && <p className="error-banner" role="alert">削除を確かめられませんでした。{deleteError}</p>}
      {incidentFailed && (
        <p className="error-banner" role="alert">インシデントの詳細は読み直せませんでした。紐付けた行と経過は、前に読んだ内容のままです。</p>
      )}
      <ListState
        list={list}
        noun="保存した要約"
        hasRows={items.length > 0}
        timeZone={timeZone}
        retryLabel="保存した要約を再試行"
        empty={loaded.unsupported ? INCIDENT_LLM_OLD_SERVER : '保存した要約はありません。'}
      >
        <ul className="saved-llm-texts__list" aria-labelledby={headingId}>
          {items.map((item) => (
            <SavedLlmTextRow
              key={item.id}
              item={item}
              timeZone={timeZone}
              toggleId={toggleId(item.id)}
              result={{ renderEvidence, evidenceHint: EVIDENCE_HINT, sectionActions }}
              actions={canDelete && (
                <button
                  id={deleteId(item.id)}
                  type="button"
                  className="btn btn--danger"
                  aria-disabled={deleting !== null ? 'true' : undefined}
                  aria-label={`${deleting === item.id ? '削除中…' : '削除'}: ${nameOf(item)}`}
                  onClick={() => void remove(item)}
                >
                  {deleting === item.id ? '削除中…' : '削除'}
                </button>
              )}
            />
          ))}
        </ul>
      </ListState>
      <p className="visually-hidden" role="status">{announce}</p>
      {dialog}
    </section>
  )
}
