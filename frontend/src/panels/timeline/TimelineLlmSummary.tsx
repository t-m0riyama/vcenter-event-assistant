import { useCallback, useEffect, useEffectEvent, useId, useRef, useState } from 'react'

import { ApiError, waitForRetryAfter } from '../../api'
import {
  generateIncidentLlmText, getIncidentLlmText, incidentLlmGenerateFailure, incidentLlmPreviewErrorMessage,
  isAggregationBusy, listIncidentLlmTexts, previewIncidentLlmText,
} from '../../api/incidentLlmTexts'
import { listIncidents } from '../../api/incidents'
import type { IncidentList } from '../../api/schemas/incidents'
import {
  INCIDENT_LLM_KINDS, type IncidentLlmKind, type IncidentLlmPreview, type IncidentLlmTargetScope, type IncidentLlmText,
} from '../../api/schemas/incidentLlmTexts'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { anySignal, timeoutSignal } from '../../utils/abortSignals'
import { toErrorMessage } from '../../utils/errors'
import { INCIDENT_LLM_KIND_LABELS, INCIDENT_STATUS_LABELS, incidentActorName } from '../incidents/incidentLabels'
import { LlmPreview } from './LlmPreview'
import { LlmResult } from './LlmResult'

/** 生成の材料に選べるインシデント（解決済みの報告書の下書きもあるので、解決済みも含める）。 */
const STATUSES = ['open', 'monitoring', 'resolved'] as const

/**
 * 範囲を切り替えてから作り直すまで待つ時間。プレビューはタイムラインの読み込みと同じレート制限の枠を使うので、
 * すばやく切り替えても最後の選択で 1 回だけ送る。
 */
const REMAKE_DELAY_MS = 500
/** 集計の枠の取り合い（503）のとき、プレビューの作成をやり直すまで待つ秒数。やり直しは 1 回だけ。 */
const BUSY_RETRY_SECONDS = 1.5

type Choice = { incidentId: string; kind: IncidentLlmKind; scope: IncidentLlmTargetScope }
type Item = IncidentList['items'][number]
/** 応答が届かなかった生成。送る前からあった文を除き、同じ種類・範囲・期間・生成した人の文を探す。 */
type Uncertain = {
  incidentId: string
  before: ReadonlySet<number>
  preview: Pick<IncidentLlmPreview, 'kind' | 'target_scope' | 'period_from' | 'period_to'>
  generatedBy: string | null
}

const sameInstant = (a: string, b: string) => Date.parse(a) === Date.parse(b)

/** 同じ件名を見分けられるよう、開始の時刻（無ければ作成の時刻）と短い ID を添える。 */
function incidentChoiceLabel(item: Item, timeZone: string): string {
  const at = item.started_at ? `開始 ${formatIsoInTimeZone(item.started_at, timeZone)}` : `作成 ${formatIsoInTimeZone(item.created_at, timeZone)}`
  return `${item.title}（${at}・ID ${item.id.slice(0, 8)}）`
}

/**
 * タイムラインの「LLM で要約」の区画（Issue #555 の PR E1・E2）。インシデントと種類と対象の範囲を選び、
 * 送る内容を確かめてから LLM に送り、結果を出す。表示の条件（operator 以上、機能が有効で使える）は呼ぶ側で決める。
 *
 * プレビューの要求は同時に 1 件まで。取り消してもサーバーの組み立ては止まらないので、作っている間の新しい要求は待たせ、
 * 終わってから最新の選択で 1 回だけ送る。古い世代の応答は捨てる。
 *
 * 生成は取り消せない（frontend.md の取り消せない操作）。送っている間は選択を止め、応答が届かなければ同じプレビューで
 * 送り直させず、送る前からあった文を除いて保存した文を探す。
 */
export function TimelineLlmSummary({
  vcenters, timeoutSeconds, timeZone = 'UTC', active = true, incidentsRevision = 0, timelineLoading = false,
}: {
  vcenters: readonly { id: string; name: string }[]
  /** サーバーの LLM の時間切れ（`GET /config` の `incident_llm_summary_timeout_seconds`）。画面はこれに 60 秒を足して待つ。 */
  timeoutSeconds: number
  timeZone?: string
  /** タブが表に出たときに、インシデントの一覧を読み直す。 */
  active?: boolean
  /** 変わったら一覧を読み直す（タイムラインからインシデントを作ったときなど）。 */
  incidentsRevision?: number
  /** タイムラインを読み込んでいる間は、同じ集計の枠を取り合うので、プレビューを作らない。 */
  timelineLoading?: boolean
}) {
  const { me } = useAuth()
  const authEnabled = me.auth_enabled
  const headingId = useId()
  const [list, setList] = useState<IncidentList | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [listRevision, setListRevision] = useState(0)
  const [choice, setChoice] = useState<Choice>({ incidentId: '', kind: 'investigation_summary', scope: 'all' })
  const [preview, setPreview] = useState<IncidentLlmPreview | null>(null)
  const [loading, setLoading] = useState(false)
  /** 集計の枠の取り合い（503）で、やり直しを待っている。 */
  const [retrying, setRetrying] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /** 残り時間の目安の起点。プレビューを受け取ったときと、その後 1 分ごとに今の時刻にする。 */
  const [now, setNow] = useState(0)
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  const [result, setResult] = useState<{ text: IncidentLlmText; dropped: number; recovered: boolean } | null>(null)
  const [uncertain, setUncertain] = useState<Uncertain | null>(null)
  const [searching, setSearching] = useState(false)
  const [searchNote, setSearchNote] = useState<string | null>(null)
  /** 部品を外したときに、生成と探す要求を止める。 */
  const lifecycle = useRef(new AbortController())
  /** 選び直すたびに進める世代。古い世代の応答は画面に出さない。 */
  const generation = useRef(0)
  /** 進行中の要求（世代を問わない）。 */
  const inflight = useRef<AbortController | null>(null)
  /** 進行中の要求が終わったら送る、最新の選択。 */
  const queued = useRef<Choice | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** やり直しの待ち。選び直したら止める。 */
  const retryWait = useRef<AbortController | null>(null)
  /** タイムラインの読み込みが終わってから送る、範囲の切り替えによる作り直し。 */
  const afterTimeline = useRef<Choice | null>(null)
  const timelineLoadingRef = useRef(timelineLoading)
  useEffect(() => { timelineLoadingRef.current = timelineLoading }, [timelineLoading])
  /** 一覧を読み終えたときに、その時点の選択と照らし合わせるため。 */
  const choiceRef = useRef(choice)
  useEffect(() => { choiceRef.current = choice }, [choice])

  function discard({ keepError = false } = {}) {
    generation.current += 1
    queued.current = null
    afterTimeline.current = null
    retryWait.current?.abort()
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
    setPreview(null)
    setLoading(false)
    setRetrying(false)
    setResult(null)
    setUncertain(null)
    setSearchNote(null)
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
        // 送っている間は、送った先の表示を消さない（応答を受けてから出す）。
        if (!sendingRef.current && current.incidentId !== '' && !data.items.some((item) => item.id === current.incidentId)) {
          setChoice({ ...current, incidentId: '' })
          discard({ keepError: true })
        }
      },
      (err: unknown) => { if (!controller.signal.aborted) setListError(toErrorMessage(err)) },
    )
    return () => controller.abort()
    // 呼ぶ側が知らせたとき（incidentsRevision）も読み直す。
  }, [listRevision, incidentsRevision])


  useEffect(() => {
    const controller = new AbortController()
    lifecycle.current = controller
    return () => {
      controller.abort()
      inflight.current?.abort()
      retryWait.current?.abort()
      if (timer.current !== null) clearTimeout(timer.current)
    }
  }, [])

  // プレビューの期限。残り時間は 1 分ごとに進め、切れたら捨てて作り直させる（判定は端末の時計による目安で、
  // 実際に断るのはサーバーの 409）。送っている間は消さない。
  const expire = useEffectEvent(() => {
    if (sendingRef.current) return
    discard()
    setError('プレビューの期限が切れました。「送る内容を確かめる」で作り直してください。')
  })
  useEffect(() => {
    if (!preview) return
    const tick = setInterval(() => setNow(Date.now()), 60_000)
    const end = setTimeout(expire, Math.max(0, Date.parse(preview.expires_at) - Date.now()))
    return () => {
      clearInterval(tick)
      clearTimeout(end)
    }
  }, [preview])


  const start = (next: Choice) => {
    const mine = generation.current
    const controller = new AbortController()
    inflight.current = controller
    const settle = (apply: () => void) => {
      inflight.current = null
      setRetrying(false)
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
    const request = () => previewIncidentLlmText(next.incidentId, { kind: next.kind, target_scope: next.scope }, controller.signal)
    // 集計の枠の取り合い（503）だけ、少し待って 1 回やり直す。待つ間に選び直したら、待ちを止めて捨てる（世代）。
    const attempt = request().catch(async (err: unknown) => {
      if (!isAggregationBusy(err) || generation.current !== mine) throw err
      const wait = new AbortController()
      retryWait.current = wait
      setRetrying(true)
      try {
        await waitForRetryAfter(BUSY_RETRY_SECONDS, wait.signal)
      } catch {
        throw err
      } finally {
        if (retryWait.current === wait) retryWait.current = null
      }
      // 選び直すと discard() が待ちを止めるので、ここまで来たのは同じ世代のときだけ。
      return request()
    })
    attempt.then(
      (data) => settle(() => {
        setPreview(data)
        setNow(Date.now())
      }),
      (err: unknown) => settle(() => {
        setError(incidentLlmPreviewErrorMessage(err))
        if (err instanceof ApiError && err.status === 404 && err.detail === 'Incident not found') reloadList()
      }),
    )
  }

  /** 進行中の要求があれば終わるまで待たせ、無ければすぐ送る。 */
  const send = (next: Choice) => {
    setPreview(null)
    setResult(null)
    setUncertain(null)
    setSearchNote(null)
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
      // タイムラインを読み込んでいる間は、終わってから送る（同じ集計の枠を取り合わない）。
      if (timelineLoadingRef.current) afterTimeline.current = next
      else send(next)
    }, REMAKE_DELAY_MS)
  }

  const sendAfterTimeline = useEffectEvent(() => {
    const next = afterTimeline.current
    afterTimeline.current = null
    if (next) send(next)
  })
  useEffect(() => {
    if (!timelineLoading) sendAfterTimeline()
  }, [timelineLoading])

  /** 応答が届かなかった生成の文を、保存した文の一覧から探す。見つかれば 1 件を読んで出す。 */
  const search = async (target: Uncertain) => {
    const signal = lifecycle.current.signal
    setSearching(true)
    setSearchNote(null)
    try {
      const items = await listIncidentLlmTexts(target.incidentId, signal)
      const found = items.find((item) => !target.before.has(item.id) && item.kind === target.preview.kind
        && item.target_scope === target.preview.target_scope
        && sameInstant(item.period_from, target.preview.period_from) && sameInstant(item.period_to, target.preview.period_to)
        && (target.generatedBy === null || item.generated_by === target.generatedBy))
      if (found) {
        const text = await getIncidentLlmText(target.incidentId, found.id, signal)
        setResult({ text, dropped: 0, recovered: true })
        setUncertain(null)
      } else {
        setSearchNote('まだ見つかりません。サーバーで生成が続いているときは、少し待ってからもう一度確かめてください。')
      }
    } catch (err) {
      if (!signal.aborted) setSearchNote(`保存した文の一覧を読めませんでした。${toErrorMessage(err)}`)
    } finally {
      if (!signal.aborted) setSearching(false)
    }
  }

  /** プレビューを LLM に送る。送る前からあった文を控えておき、応答が届かなかったときに探す手掛かりにする。 */
  const generate = async () => {
    if (!preview || sendingRef.current) return
    const incidentId = choice.incidentId
    const signal = lifecycle.current.signal
    sendingRef.current = true
    setSending(true)
    setError(null)
    try {
      let before: Set<number>
      try {
        before = new Set((await listIncidentLlmTexts(incidentId, signal)).map((item) => item.id))
      } catch (err) {
        if (!signal.aborted) setError(`保存した文の一覧を読めないため、送りませんでした。${toErrorMessage(err)}`)
        return
      }
      try {
        const text = await generateIncidentLlmText(
          incidentId, { preview_id: preview.preview_id, input_sha256: preview.input_sha256 },
          anySignal([signal, timeoutSignal((timeoutSeconds + 60) * 1000)]),
        )
        setPreview(null)
        setResult({ text, dropped: text.dropped_sentences, recovered: false })
      } catch (err) {
        if (signal.aborted) return
        const failure = incidentLlmGenerateFailure(err)
        if (failure.outcome === 'keep') {
          setError(failure.message)
          return
        }
        setPreview(null)
        if (failure.outcome === 'remake') {
          setError(failure.message)
          if (err instanceof ApiError && err.errorCode === 'incident_gone') reloadList()
          return
        }
        const target = { incidentId, before, preview, generatedBy: authEnabled ? incidentActorName(me) : null }
        setUncertain(target)
        void search(target)
      }
    } finally {
      sendingRef.current = false
      if (!signal.aborted) setSending(false)
    }
  }

  const vcenterName = (id: string) => vcenters.find((v) => v.id === id)?.name ?? id
  const selected = list?.items.find((item) => item.id === choice.incidentId)
  const over = preview !== null && preview.estimated_input_tokens > preview.max_input_tokens
  const remaining = preview ? Math.max(0, Math.ceil((Date.parse(preview.expires_at) - now) / 60_000)) : 0
  const status = sending ? 'LLM に送っています。' : result ? 'LLM の文を表示しました。'
    : retrying ? '混み合っていたため、やり直しを待っています。'
      : loading ? '送る内容を作っています。' : preview ? '送る内容を表示しました。' : ''
  const confirmHintId = `${headingId}-confirm-hint`

  return (
    <section className="timeline-records__frame timeline-llm-summary" aria-labelledby={headingId}>
      <h3 id={headingId} className="timeline-section-title">LLM で要約</h3>
      <p className="hint">
        {'インシデントに紐付けた記録を匿名化して LLM に送る内容を作り、確かめてから送ります。LLM の文は原因を断定するものではありません。'}
      </p>
      <div className="timeline-llm-summary__fields">
        {listError ? (
          <p className="error-banner" role="alert">{listError}</p>
        ) : (
          <label>インシデント
            <select value={choice.incidentId} disabled={list === null || sending} aria-busy={list === null}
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
        <button type="button" className="btn btn--gray" disabled={sending} onClick={reloadList}>インシデントの一覧を読み直す</button>
        <label>種類
          <select value={choice.kind} disabled={sending} onChange={(event) => choose({ kind: event.target.value as IncidentLlmKind })}>
            {INCIDENT_LLM_KINDS.map((kind) => <option key={kind} value={kind}>{INCIDENT_LLM_KIND_LABELS[kind]}</option>)}
          </select>
        </label>
        <fieldset className="timeline-llm-summary__scope" disabled={sending}>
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
        <button type="button" className="btn btn--filled"
          disabled={loading || sending || timelineLoading || choice.incidentId === ''} aria-describedby={confirmHintId}
          onClick={() => { if (!loading && !sendingRef.current && !timelineLoading) send(choice) }}>
          {retrying ? 'やり直しています…' : loading ? '作っています…' : '送る内容を確かめる'}
        </button>
        <p className="hint" id={confirmHintId}>
          {retrying
            ? '集計が混み合っていたため、少し待ってからもう一度作ります。'
            : timelineLoading
              ? 'タイムラインを読み込んでいる間は作れません（同じ集計の枠を使うため）。読み込みが終わると押せます。'
              : 'この操作では LLM に送りません。'}
        </p>
      </div>
      <p className="visually-hidden" role="status">{status}</p>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {preview && selected && (
        <>
          <LlmPreview preview={preview} incidentLabel={incidentChoiceLabel(selected, timeZone)} authEnabled={authEnabled}
            vcenterName={vcenterName} timeZone={timeZone} />
          <div className="timeline-llm-summary__action timeline-llm-summary__action--send">
            <button type="button" className="btn btn--filled" disabled={sending || over} onClick={() => void generate()}>
              {sending ? '送っています…' : 'LLM に送る'}
            </button>
            <p className="hint">
              {sending
                ? `送っています。応答まで最大 ${timeoutSeconds + 60} 秒ほどかかります。この画面を離れても、サーバーでは生成が続き、文は保存されます（取り消せません）。`
                : over
                  ? '見積もりの入力トークン数が上限を超えているため、送れません。減らし方は上の「見積もりの入力トークン数」を見てください。'
                  : `上の「LLM に送る内容」を LLM に送ります。対応表は送りません。送った後は取り消せません。プレビューの残りは約 ${remaining} 分です（端末の時計で数えた目安）。`}
            </p>
          </div>
        </>
      )}
      {uncertain && (
        <div className="timeline-llm-summary__uncertain" role="alert">
          <p>
            {`応答が届かなかったため、生成できたかは分かりません。サーバーでは LLM への要求が続いていて、最大 ${timeoutSeconds} 秒ほどで文が保存されることがあります。同じプレビューでは送り直せません。保存した文を探して確かめてください。`}
          </p>
          {searchNote && <p>{searchNote}</p>}
          <button type="button" className="btn btn--gray" disabled={searching} onClick={() => void search(uncertain)}>
            {searching ? '探しています…' : '保存されたかを確かめる'}
          </button>
        </div>
      )}
      {result && (
        <>
          {result.recovered && <p className="hint">応答は届きませんでしたが、保存した文が見つかりました。</p>}
          <LlmResult text={result.text} dropped={result.dropped} timeZone={timeZone} />
        </>
      )}
    </section>
  )
}
