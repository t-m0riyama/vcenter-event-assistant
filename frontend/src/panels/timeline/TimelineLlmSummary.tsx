import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { incidentLlmPreviewErrorMessage, previewIncidentLlmText } from '../../api/incidentLlmTexts'
import { listIncidents } from '../../api/incidents'
import type { IncidentList } from '../../api/schemas/incidents'
import {
  INCIDENT_LLM_KINDS, type IncidentLlmKind, type IncidentLlmPreview, type IncidentLlmTargetScope,
} from '../../api/schemas/incidentLlmTexts'
import { useAuth } from '../../auth/useAuth'
import { toErrorMessage } from '../../utils/errors'
import { INCIDENT_STATUS_LABELS } from '../incidents/incidentLabels'
import { LlmPreview } from './LlmPreview'

const KIND_LABELS: Record<IncidentLlmKind, string> = {
  investigation_summary: '調査の要約',
  incident_summary_draft: '要約欄の下書き',
  report_draft: '報告書の下書き',
}

/** 生成の材料に選べるインシデント（解決済みの報告書の下書きもあるので、解決済みも含める）。 */
const STATUSES = ['open', 'monitoring', 'resolved'] as const

type Choice = { incidentId: string; kind: IncidentLlmKind; scope: IncidentLlmTargetScope }

/**
 * タイムラインの「LLM で要約」の区画（Issue #555 の PR E1）。インシデントと種類と対象の範囲を選び、送る内容を確かめる。
 * 生成（送る操作）は PR E2 で足す。表示の条件（operator 以上、機能が有効で使える）は呼ぶ側で決める。
 */
export function TimelineLlmSummary({ vcenters, timeZone = 'UTC' }: {
  vcenters: readonly { id: string; name: string }[]
  timeZone?: string
}) {
  const authEnabled = useAuth().me.auth_enabled
  const headingId = useId()
  const [list, setList] = useState<IncidentList | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [listRevision, setListRevision] = useState(0)
  const [choice, setChoice] = useState<Choice>({ incidentId: '', kind: 'investigation_summary', scope: 'all' })
  const [preview, setPreview] = useState<IncidentLlmPreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /** 進行中の要求。選び直したら取り消し、遅れて届いた応答は捨てる。 */
  const request = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void listIncidents({ statuses: STATUSES, signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setList(data) },
      (err: unknown) => { if (!controller.signal.aborted) setListError(toErrorMessage(err)) },
    )
    return () => controller.abort()
  }, [listRevision])

  useEffect(() => () => request.current?.abort(), [])

  const discard = () => {
    request.current?.abort()
    request.current = null
    setPreview(null)
    setLoading(false)
    setError(null)
  }

  const makePreview = useCallback(async (next: Choice) => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setPreview(null)
    setError(null)
    setLoading(true)
    try {
      const data = await previewIncidentLlmText(next.incidentId, { kind: next.kind, target_scope: next.scope }, controller.signal)
      if (request.current === controller) setPreview(data)
    } catch (err) {
      if (request.current === controller) setError(incidentLlmPreviewErrorMessage(err))
    } finally {
      if (request.current === controller) {
        request.current = null
        setLoading(false)
      }
    }
  }, [])

  const choose = (patch: Partial<Choice>) => {
    const next = { ...choice, ...patch }
    // 対象の範囲だけを替えたときは、見ていた（作っていた）プレビューを新しい範囲で作り直す（計画書 13.8）。
    const remake = patch.scope !== undefined && next.incidentId !== '' && (preview !== null || loading)
    discard()
    setChoice(next)
    if (remake) void makePreview(next)
  }

  const vcenterName = (id: string) => vcenters.find((v) => v.id === id)?.name ?? id

  return (
    <section className="timeline-records__frame timeline-llm-summary" aria-labelledby={headingId}>
      <h3 id={headingId} className="timeline-section-title">LLM で要約（送る内容の確認）</h3>
      <p className="hint">
        インシデントに紐付けた記録を匿名化して外部の LLM に送り、要約や下書きを作ります。送る前に、ここで送る内容を確かめます。
        LLM の文は原因を断定するものではありません。
      </p>
      <div className="timeline-llm-summary__fields">
        {listError ? (
          <div className="timeline-llm-summary__list-error">
            <p className="error-banner" role="alert">{listError}</p>
            <button type="button" className="btn btn--gray" onClick={() => {
              setListError(null)
              setListRevision((n) => n + 1)
            }}>インシデントの一覧を再試行</button>
          </div>
        ) : (
          <label>インシデント
            <select value={choice.incidentId} disabled={list === null} aria-busy={list === null}
              onChange={(event) => choose({ incidentId: event.target.value })}>
              <option value="">
                {list === null ? '読み込み中…' : list.items.length === 0 ? 'インシデントはありません' : '選択してください'}
              </option>
              {list?.items.map((item) => (
                <option key={item.id} value={item.id}>{item.title}（{INCIDENT_STATUS_LABELS[item.status]}）</option>
              ))}
            </select>
          </label>
        )}
        <label>種類
          <select value={choice.kind} onChange={(event) => choose({ kind: event.target.value as IncidentLlmKind })}>
            {INCIDENT_LLM_KINDS.map((kind) => <option key={kind} value={kind}>{KIND_LABELS[kind]}</option>)}
          </select>
        </label>
        <fieldset className="timeline-llm-summary__scope">
          <legend>対象の範囲</legend>
          {(['all', 'linked'] as const).map((scope) => (
            <label key={scope}>
              <input type="radio" name={`${headingId}-scope`} value={scope} checked={choice.scope === scope}
                onChange={() => choose({ scope })} />
              {scope === 'all' ? '対象を絞らない' : '紐付いた対象に絞る'}
            </label>
          ))}
        </fieldset>
      </div>
      {list !== null && list.total > list.items.length && (
        <p className="hint">新しい順に {list.items.length} 件まで出しています。</p>
      )}
      <button type="button" className="btn btn--filled" disabled={loading || choice.incidentId === ''}
        onClick={() => { if (!loading) void makePreview(choice) }}>
        {loading ? '作っています…' : '送る内容を確かめる'}
      </button>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {preview && (
        <LlmPreview preview={preview} authEnabled={authEnabled} vcenterName={vcenterName} timeZone={timeZone} />
      )}
    </section>
  )
}
