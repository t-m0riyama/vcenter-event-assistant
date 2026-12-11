import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { incidentLlmPreviewErrorMessage, previewIncidentLlmText } from '../../api/incidentLlmTexts'
import { listIncidents } from '../../api/incidents'
import type { IncidentList } from '../../api/schemas/incidents'
import {
  INCIDENT_LLM_KINDS, type IncidentLlmKind, type IncidentLlmPreview, type IncidentLlmTargetScope,
} from '../../api/schemas/incidentLlmTexts'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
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

/**
 * 範囲を切り替えてから作り直すまで待つ時間。プレビューはタイムラインの読み込みと同じレート制限の枠を使うので、
 * すばやく切り替えても最後の選択で 1 回だけ送る。
 */
const REMAKE_DELAY_MS = 500

type Choice = { incidentId: string; kind: IncidentLlmKind; scope: IncidentLlmTargetScope }
type Item = IncidentList['items'][number]

/** 同じ件名を見分けられるよう、開始の時刻（無ければ作成の時刻）と短い ID を添える。 */
function incidentChoiceLabel(item: Item, timeZone: string): string {
  const at = item.started_at ? `開始 ${formatIsoInTimeZone(item.started_at, timeZone)}` : `作成 ${formatIsoInTimeZone(item.created_at, timeZone)}`
  return `${item.title}（${at}・ID ${item.id.slice(0, 8)}）`
}

/**
 * タイムラインの「LLM で要約」の区画（Issue #555 の PR E1）。インシデントと種類と対象の範囲を選び、送る内容を確かめる。
 * 生成（送る操作）は PR E2 で足す。表示の条件（operator 以上、機能が有効で使える）は呼ぶ側で決める。
 *
 * 要求は同時に 1 件まで。取り消してもサーバーの組み立ては止まらないので、作っている間の新しい要求は待たせ、
 * 終わってから最新の選択で 1 回だけ送る。古い世代の応答は捨てる。
 */
export function TimelineLlmSummary({ vcenters, timeZone = 'UTC', active = true, incidentsRevision = 0 }: {
  vcenters: readonly { id: string; name: string }[]
  timeZone?: string
  /** タブが表に出たときに、インシデントの一覧を読み直す。 */
  active?: boolean
  /** 変わったら一覧を読み直す（タイムラインからインシデントを作ったときなど）。 */
  incidentsRevision?: number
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
  /** 選び直すたびに進める世代。古い世代の応答は画面に出さない。 */
  const generation = useRef(0)
  /** 進行中の要求（世代を問わない）。 */
  const inflight = useRef<AbortController | null>(null)
  /** 進行中の要求が終わったら送る、最新の選択。 */
  const queued = useRef<Choice | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** 一覧を読み終えたときに、その時点の選択と照らし合わせるため。 */
  const choiceRef = useRef(choice)
  useEffect(() => { choiceRef.current = choice }, [choice])

  function discard({ keepError = false } = {}) {
    generation.current += 1
    queued.current = null
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
    setPreview(null)
    setLoading(false)
    if (!keepError) setError(null)
  }

  // タブが表に出たときに読み直す（初めの描画では読み直さない）。前の値を状態に持ち、描画の中で比べる。
  const [wasActive, setWasActive] = useState(active)
  if (wasActive !== active) {
    setWasActive(active)
    if (active) {
      setListError(null)
      setListRevision((n) => n + 1)
    }
  }

  const reloadList = useCallback(() => {
    setListError(null)
    setListRevision((n) => n + 1)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void listIncidents({ statuses: STATUSES, signal: controller.signal }).then(
      (data) => {
        if (controller.signal.aborted) return
        setList(data)
        setListError(null)
        // 選んでいたインシデントが一覧から消えたら、選択を外す（失敗の文は残す）。
        const current = choiceRef.current
        if (current.incidentId !== '' && !data.items.some((item) => item.id === current.incidentId)) {
          setChoice({ ...current, incidentId: '' })
          discard({ keepError: true })
        }
      },
      (err: unknown) => { if (!controller.signal.aborted) setListError(toErrorMessage(err)) },
    )
    return () => controller.abort()
    // 呼ぶ側が知らせたとき（incidentsRevision）も読み直す。
  }, [listRevision, incidentsRevision])


  useEffect(() => () => {
    inflight.current?.abort()
    if (timer.current !== null) clearTimeout(timer.current)
  }, [])


  const start = (next: Choice) => {
    const mine = generation.current
    const controller = new AbortController()
    inflight.current = controller
    const settle = (apply: () => void) => {
      inflight.current = null
      const waiting = queued.current
      queued.current = null
      if (waiting) {
        start(waiting)
        return
      }
      if (generation.current !== mine) return
      apply()
      setLoading(false)
    }
    previewIncidentLlmText(next.incidentId, { kind: next.kind, target_scope: next.scope }, controller.signal).then(
      (data) => settle(() => setPreview(data)),
      (err: unknown) => settle(() => {
        setError(incidentLlmPreviewErrorMessage(err))
        if (err instanceof ApiError && err.status === 404 && err.detail === 'Incident not found') reloadList()
      }),
    )
  }

  /** 進行中の要求があれば終わるまで待たせ、無ければすぐ送る。 */
  const send = (next: Choice) => {
    setPreview(null)
    setError(null)
    setLoading(true)
    if (inflight.current) queued.current = next
    else start(next)
  }

  const choose = (patch: Partial<Choice>) => {
    const next = { ...choice, ...patch }
    // 対象の範囲だけを替えたときは、見ていた（作っていた・断られた）プレビューを新しい範囲で作り直す（計画書 13.8）。
    const remake = patch.scope !== undefined && next.incidentId !== '' && (preview !== null || loading || error !== null)
    discard()
    setChoice(next)
    if (!remake) return
    setLoading(true)
    timer.current = setTimeout(() => {
      timer.current = null
      send(next)
    }, REMAKE_DELAY_MS)
  }

  const vcenterName = (id: string) => vcenters.find((v) => v.id === id)?.name ?? id
  const selected = list?.items.find((item) => item.id === choice.incidentId)
  const status = loading ? '送る内容を作っています。' : preview ? '送る内容を表示しました。' : ''

  return (
    <section className="timeline-records__frame timeline-llm-summary" aria-labelledby={headingId}>
      <h3 id={headingId} className="timeline-section-title">LLM で要約（送る内容の確認）</h3>
      <p className="hint">
        インシデントに紐付けた記録を匿名化して、LLM に送る内容を作ります。ここでは送る内容を確かめるだけです。
        LLM の文は原因を断定するものではありません。
      </p>
      <div className="timeline-llm-summary__fields">
        {listError ? (
          <p className="error-banner" role="alert">{listError}</p>
        ) : (
          <label>インシデント
            <select value={choice.incidentId} disabled={list === null} aria-busy={list === null}
              onChange={(event) => choose({ incidentId: event.target.value })}>
              <option value="">
                {list === null ? '読み込み中…' : list.items.length === 0 ? 'インシデントはありません' : '選択してください'}
              </option>
              {list?.items.map((item) => (
                <option key={item.id} value={item.id}>
                  {INCIDENT_STATUS_LABELS[item.status]}: {incidentChoiceLabel(item, timeZone)}
                </option>
              ))}
            </select>
          </label>
        )}
        <button type="button" className="btn btn--gray" onClick={reloadList}>インシデントの一覧を読み直す</button>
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
        <p className="hint">
          新しい順に {list.items.length} 件まで出しています。それより古いインシデントは、この版では選べません。
        </p>
      )}
      <div className="timeline-llm-summary__action">
        <button type="button" className="btn btn--filled" disabled={loading || choice.incidentId === ''}
          onClick={() => { if (!loading) send(choice) }}>
          {loading ? '作っています…' : '送る内容を確かめる'}
        </button>
        <p className="hint">この操作では LLM に送りません。この版では、まだ生成できません。</p>
      </div>
      <p className="visually-hidden" role="status">{status}</p>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {preview && selected && (
        <LlmPreview preview={preview} incidentLabel={incidentChoiceLabel(selected, timeZone)} authEnabled={authEnabled}
          vcenterName={vcenterName} timeZone={timeZone} />
      )}
    </section>
  )
}
