import { useCallback, useEffect, useEffectEvent, useId, useMemo, useRef, useState } from 'react'

import { ApiError, waitForRetryAfter } from '../../api'
import {
  generateIncidentLlmText, getIncidentLlmText, INCIDENT_LLM_READ_TIMEOUT_MS, incidentLlmGenerateFailure,
  incidentLlmPreviewErrorMessage, incidentLlmReadErrorMessage, isAggregationBusy, listIncidentLlmTexts,
  previewIncidentLlmText,
} from '../../api/incidentLlmTexts'
import { listIncidents } from '../../api/incidents'
import type { IncidentList } from '../../api/schemas/incidents'
import {
  INCIDENT_LLM_KINDS, type IncidentLlmKind, type IncidentLlmPreview, type IncidentLlmTargetScope, type IncidentLlmText,
  type IncidentLlmTextSummary,
} from '../../api/schemas/incidentLlmTexts'
import { useAuth } from '../../auth/useAuth'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { incidentHash } from '../../routing/incidentHash'
import { anySignal, timeoutSignal } from '../../utils/abortSignals'
import { toErrorMessage } from '../../utils/errors'
import { INCIDENT_LLM_KIND_LABELS, INCIDENT_STATUS_LABELS } from '../incidents/incidentLabels'
import { LlmPreview } from './LlmPreview'
import { LlmResult } from './LlmResult'
import {
  loadUncertain, removeUncertain, saveUncertain, uncertainStorageOwner, uncertainStorageWritable,
} from './llmUncertainStorage'

/** 生成の材料に選べるインシデント（解決済みの報告書の下書きもあるので、解決済みも含める）。 */
const STATUSES = ['open', 'monitoring', 'resolved'] as const

/**
 * 範囲を切り替えてから作り直すまで待つ時間。プレビューはタイムラインの読み込みと同じレート制限の枠を使うので、
 * すばやく切り替えても最後の選択で 1 回だけ送る。
 */
const REMAKE_DELAY_MS = 500
/** 集計の枠の取り合い（503）のとき、プレビューの作成をやり直すまで待つ秒数。やり直しは 1 回だけ。 */
const BUSY_RETRY_SECONDS = 1.5

/**
 * 応答が届かなかった生成で、サーバーの生成が終わるはずの時刻までの余裕。設定の時間切れ（LLM の呼び出し）に、
 * 材料を読む・保存する時間を見込んで足す（画面が応答を待つ時間と同じ）。
 */
const SERVER_MARGIN_SECONDS = 60

/** 条件の合う文が多いときに、すぐに見せる件数（古い順）。残りは「ほか N 件」を開くと出る。 */
const MATCHES_SHOWN = 10

/** setTimeout が待てる最も長い時間（これを超えるとすぐに呼ばれる）。 */
const MAX_TIMER_MS = 2 ** 31 - 1

/** 保存した文を後から読む場所（Issue #555 の PR F2a・G）。 */
const SAVED_NOTE = '保存した文は、画面を離れたり読み直したりした後も、インシデントの詳細とチャットのタブの「保存した要約」で読めます。'

type Choice = { incidentId: string; kind: IncidentLlmKind; scope: IncidentLlmTargetScope }
type Item = IncidentList['items'][number]
/** 選択肢に出す項目。一覧（新しい順に 50 件）に無いインシデントも、詳細から渡されれば選べる。 */
export type LlmIncident = Pick<Item, 'id' | 'title' | 'status' | 'started_at' | 'created_at'>
/**
 * 応答が届かなかった生成（インシデントごと）。保存した文が見つかるか、生成が終わるはずの時刻（`deadline`、端末の時計）を
 * 過ぎてから探して見つからず利用者が送り直す準備を選ぶまで、そのインシデントでは送る内容を作らせない（二重に送らない）。
 */
type Uncertain = {
  incidentId: string
  /** 送る前からあった文。 */
  before: ReadonlySet<number>
  preview: Pick<IncidentLlmPreview, 'kind' | 'period_from' | 'period_to' | 'input_sha256'>
  /** 認証が有効なら、送った利用者の利用者名（表示名は変わるので照合に使わない）。無効なら null で、生成した人を見ない。 */
  actorUsername: string | null
  /** 送った時刻（端末の時計）。ストレージの値の古さを決める。 */
  sentAt: number
  deadline: number
  /** sessionStorage に残せた（ページを読み直しても戻る）。残せなければ、箱にそのことを書く。 */
  persistent: boolean
  /** ストレージから戻した（応答を受け取る前に画面が閉じられたか、応答が届かなかった）。 */
  restored: boolean
  /** 時刻を過ぎた（「最大 N 秒」の文を消し、時刻を過ぎて探した結果で送り直す準備を許す）。 */
  passed: boolean
  /** 時刻を過ぎてから探し、見つからなかった。 */
  emptyAfterDeadline: boolean
  note: string | null
  /** 条件の合う文が 2 件以上（古い順）。どれが今回の文かは決めつけず、利用者に選ばせる。 */
  matches: readonly IncidentLlmTextSummary[]
}

const sameInstant = (a: string, b: string) => Date.parse(a) === Date.parse(b)

/**
 * サーバーの生成した人（`incident_actor_name`）は「表示名（利用者名）」か「利用者名」。表示名は後から変わるので、
 * 利用者名の部分（全体か、末尾の「（利用者名）」）で照合する。レルムは含まれないので、サーバーと同じく見分けない。
 */
const sameActor = (generatedBy: string, username: string) => generatedBy === username || generatedBy.endsWith(`（${username}）`)

/** 今回の文の条件: 送る前に無く、送ったプレビューと指紋・種類・期間が同じで、認証が有効なら生成した人も同じ。 */
const isMatch = (target: Uncertain) => (item: IncidentLlmTextSummary) => !target.before.has(item.id)
  && item.input_sha256 === target.preview.input_sha256 && item.kind === target.preview.kind
  && sameInstant(item.period_from, target.preview.period_from) && sameInstant(item.period_to, target.preview.period_to)
  && (target.actorUsername === null || sameActor(item.generated_by, target.actorUsername))

const oldestFirst = (a: IncidentLlmTextSummary, b: IncidentLlmTextSummary) =>
  Date.parse(a.generated_at) - Date.parse(b.generated_at) || a.id - b.id

/** 保存した文の一覧（インシデントの詳細）へのリンク。 */
function SavedTextsLink({ incidentId }: { incidentId: string }) {
  return <a className="timeline-link" href={incidentHash(incidentId)}>インシデントの詳細で「保存した要約」を見る</a>
}

/** 同じ件名を見分けられるよう、開始の時刻（無ければ作成の時刻）と短い ID を添える。 */
function incidentChoiceLabel(item: LlmIncident, timeZone: string): string {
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
 * 生成は取り消せない（frontend.md の取り消せない操作）。送っている間は選択を止め、応答が届かなければ、そのインシデントでは
 * 送る内容を作らせずに、送ったプレビューと同じ指紋の文を探す（`Uncertain`）。
 */
export function TimelineLlmSummary({
  vcenters, timeoutSeconds, timeZone = 'UTC', active = true, incidentsRevision = 0, timelineLoading = false,
  incidentToSelect = null, onIncidentSelected,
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
  /** インシデントの詳細から渡された、選ぶインシデント。受け取ったら `onIncidentSelected` を呼ぶ。 */
  incidentToSelect?: LlmIncident | null
  onIncidentSelected?: () => void
}) {
  const { me } = useAuth()
  const authEnabled = me.auth_enabled
  /** ストレージのキーの利用者の部分（利用者が替わると認証ゲートがこの画面を付け直す）。 */
  const owner = uncertainStorageOwner(me)
  const headingId = useId()
  const [list, setList] = useState<IncidentList | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  /** 詳細から渡されたインシデント。一覧に無くても選択肢に残す（見つからない 404 で外す）。 */
  const [given, setGiven] = useState<LlmIncident | null>(null)
  const givenRef = useRef(given)
  useEffect(() => { givenRef.current = given }, [given])
  const [listRevision, setListRevision] = useState(0)
  const [choice, setChoice] = useState<Choice>({ incidentId: '', kind: 'investigation_summary', scope: 'all' })
  const [preview, setPreview] = useState<IncidentLlmPreview | null>(null)
  /** プレビューの期限（端末の時計）。受け取った時刻に、サーバーの `expires_at` と `server_time` の差を足す（時計のずれを除く）。 */
  const [previewDeadline, setPreviewDeadline] = useState(0)
  const [loading, setLoading] = useState(false)
  /** 集計の枠の取り合い（503）で、やり直しを待っている。 */
  const [retrying, setRetrying] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /** 残り時間の目安の起点。プレビューを受け取ったときと、その後 1 分ごとに今の時刻にする。 */
  const [now, setNow] = useState(0)
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  const [result, setResult] = useState<{ text: IncidentLlmText; dropped: number | null; recovered: boolean } | null>(null)
  /** 応答が届かなかった生成（インシデントの ID ごと）。選び直しても、この画面を開いている間は残す。 */
  const [uncertainById, setUncertainById] = useState<Readonly<Record<string, Uncertain>>>({})
  const uncertain = uncertainById[choice.incidentId] ?? null
  const [searching, setSearching] = useState(false)
  /** 次の描画の後に読み上げの位置を移す先。 */
  const focusNext = useRef<'result' | 'error' | 'uncertain' | 'confirm' | null>(null)
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const errorRef = useRef<HTMLParagraphElement>(null)
  const uncertainRef = useRef<HTMLDivElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const target = focusNext.current
    if (target === null) return
    focusNext.current = null
    const refs = { result: resultHeading, error: errorRef, uncertain: uncertainRef, confirm: confirmRef }
    refs[target].current?.focus()
  })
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
  /** タイムラインの読み込みが終わるのを待っている、やり直しの続き。 */
  const timelineIdle = useRef(new Set<() => void>())
  useEffect(() => {
    timelineLoadingRef.current = timelineLoading
    if (timelineLoading) return
    const waiting = [...timelineIdle.current]
    timelineIdle.current.clear()
    for (const resume of waiting) resume()
  }, [timelineLoading])
  /** タイムラインを読み込んでいれば、終わるまで待つ。`signal` が止まったら投げる。 */
  const untilTimelineIdle = (signal: AbortSignal) => new Promise<void>((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason)
      return
    }
    if (!timelineLoadingRef.current) {
      resolve()
      return
    }
    const onAbort = () => {
      timelineIdle.current.delete(resume)
      reject(signal.reason)
    }
    const resume = () => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }
    timelineIdle.current.add(resume)
    signal.addEventListener('abort', onAbort, { once: true })
  })
  /** 一覧を読み終えたときに、その時点の選択と照らし合わせるため。 */
  const choiceRef = useRef(choice)
  useEffect(() => { choiceRef.current = choice }, [choice])
  const uncertainByIdRef = useRef(uncertainById)
  useEffect(() => { uncertainByIdRef.current = uncertainById }, [uncertainById])
  /**
   * 探す要求（インシデントごと）。`seq` は通し番号で、最新でない応答は捨てる。`running` の間に生成が終わるはずの時刻が
   * 来たら、重ねて探さずに `pending` を立て、終わってから 1 回だけ探す。
   */
  const searchRuns = useRef<Record<string, { seq: number; running: boolean; pending: boolean }>>({})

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
    if (!keepError) setError(null)
  }

  const updateUncertain = (incidentId: string, patch: (current: Uncertain) => Partial<Uncertain> | null) =>
    setUncertainById((all) => {
      const current = all[incidentId]
      if (!current) return all
      const next = patch(current)
      if (next === null) {
        const rest = { ...all }
        delete rest[incidentId]
        return rest
      }
      return { ...all, [incidentId]: { ...current, ...next } }
    })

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
  /** 選んでいたインシデントが消えていた。渡された分も外して、一覧で確かめ直す。 */
  const forgetIncident = () => {
    givenRef.current = null
    setGiven(null)
    reloadList()
  }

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
        if (!sendingRef.current && current.incidentId !== '' && current.incidentId !== givenRef.current?.id
          && !data.items.some((item) => item.id === current.incidentId)) {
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
    const end = setTimeout(expire, Math.max(0, previewDeadline - Date.now()))
    return () => {
      clearInterval(tick)
      clearTimeout(end)
    }
  }, [preview, previewDeadline])

  // 応答が届かなかった生成で、サーバーの生成が終わるはずの時刻を過ぎたら、1 回だけ自動で探す（選んでいるインシデントだけ）。
  const reachDeadline = useEffectEvent((target: Uncertain) => {
    updateUncertain(target.incidentId, () => ({ passed: true }))
    const run = searchRuns.current[target.incidentId]
    if (run?.running) run.pending = true
    else void search({ ...target, passed: true })
  })
  const waiting = uncertain !== null && !uncertain.passed ? uncertain : null
  const waitingId = waiting?.incidentId
  const waitingDeadline = waiting?.deadline
  useEffect(() => {
    if (waitingId === undefined || waitingDeadline === undefined) return
    let end: ReturnType<typeof setTimeout>
    // setTimeout が待てる長さを超えるときは、区切って待ち直す（早く呼ばれても、時刻の前なら「過ぎた」にしない）。
    // 戻した値の時刻は送った時刻＋設定の時間切れ＋60 秒に丸めるので、今は区切るほど長くならない（守り）。
    const arm = () => {
      end = setTimeout(() => {
        if (Date.now() < waitingDeadline) {
          arm()
          return
        }
        const target = uncertainByIdRef.current[waitingId]
        if (target) reachDeadline(target)
      }, Math.min(MAX_TIMER_MS, Math.max(0, waitingDeadline - Date.now())))
    }
    arm()
    return () => clearTimeout(end)
  }, [waitingId, waitingDeadline])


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
        // 待たせた間にタイムラインの読み込みが始まっていたら、読み込みが終わってから送る（同じ集計の枠を取り合わない）。
        if (timelineLoadingRef.current) afterTimeline.current = waiting
        else start(waiting)
        return
      }
      if (generation.current !== mine) return
      apply()
      setLoading(false)
    }
    const request = () => previewIncidentLlmText(next.incidentId, { kind: next.kind, target_scope: next.scope }, controller.signal)
    // 集計の枠の取り合い（503）だけ、少し待って 1 回やり直す。待つ間に選び直したら、待ちを止めて捨てる（世代）。
    // 503 が返る前に選び直したときは止める待ちがまだ無いので、待ちを始める前にも世代を見る。
    const attempt = request().catch(async (err: unknown) => {
      if (!isAggregationBusy(err) || generation.current !== mine) throw err
      const wait = new AbortController()
      retryWait.current = wait
      setRetrying(true)
      try {
        await waitForRetryAfter(BUSY_RETRY_SECONDS, wait.signal)
        // 待つ間にタイムラインの読み込みが始まっていたら、終わるまで待つ（同じ集計の枠を取り合わない）。
        await untilTimelineIdle(wait.signal)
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
        const at = Date.now()
        setPreview(data)
        setPreviewDeadline(at + Date.parse(data.expires_at) - Date.parse(data.server_time))
        setNow(at)
      }),
      (err: unknown) => settle(() => {
        setError(incidentLlmPreviewErrorMessage(err))
        if (err instanceof ApiError && err.status === 404 && err.detail === 'Incident not found') forgetIncident()
      }),
    )
  }

  /** 進行中の要求があれば終わるまで待たせ、無ければすぐ送る。 */
  const send = (next: Choice) => {
    setPreview(null)
    setResult(null)
    setError(null)
    setLoading(true)
    if (inflight.current) queued.current = next
    else start(next)
  }

  /** ページの読み直し・再ログインの前に残した不確かな状態を、そのインシデントを選んだときに戻す。戻した・あれば true。 */
  const restore = (incidentId: string): boolean => {
    if (incidentId === '') return false
    if (incidentId in uncertainById) return true
    const saved = loadUncertain(owner, incidentId, Date.now())
    if (saved === null) return false
    const target: Uncertain = {
      incidentId, before: new Set(saved.before),
      preview: { kind: saved.kind, period_from: saved.period_from, period_to: saved.period_to, input_sha256: saved.input_sha256 },
      actorUsername: authEnabled ? me.username : null, sentAt: saved.sent_at,
      // 書き換えられた遠い時刻で待ち続けないよう、送った時刻＋今の設定の時間切れ＋60 秒より先にしない（送った後に設定を
      // 延ばしていたら、待つ時間は短くなる）。
      deadline: Math.min(saved.deadline, saved.sent_at + (timeoutSeconds + SERVER_MARGIN_SECONDS) * 1000),
      persistent: true, restored: true, passed: false, emptyAfterDeadline: false, note: null, matches: [],
    }
    setUncertainById((all) => ({ ...all, [incidentId]: target }))
    return true
  }

  const choose = (patch: Partial<Choice>) => {
    const next = { ...choice, ...patch }
    const blocked = restore(next.incidentId)
    // 対象の範囲だけを替えたときは、見ていた（作っていた・断られた）プレビューを新しい範囲で作り直す（計画書 13.8）。
    // `!blocked` を外しても今は同じ動き（再レビューの X17）: 不確かな間はプレビュー・作成中・失敗の文がどれも無いので作り直さない。
    // 守りとして残す。
    const remake = patch.scope !== undefined && next.incidentId !== '' && !blocked
      && (preview !== null || loading || error !== null)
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

  const headingRef = useRef<HTMLHeadingElement>(null)
  /** 詳細から渡されたインシデントを選び、区画の見出しへ移る。送っている・探している間は、選択を替えない。 */
  const takeIncident = useEffectEvent((incident: LlmIncident) => {
    onIncidentSelected?.()
    if (incident.id !== choice.incidentId) {
      if (sendingRef.current || searching) {
        setError(`送っているか、保存した文を探しているため、「${incident.title}」に切り替えていません。終わってから選び直してください。`)
      } else {
        choose({ incidentId: incident.id })
        setGiven(incident)
      }
    }
    headingRef.current?.focus({ preventScroll: true })
    headingRef.current?.scrollIntoView({ block: 'start' })
  })
  useEffect(() => {
    if (active && incidentToSelect) takeIncident(incidentToSelect)
  }, [active, incidentToSelect])
  // タイムラインの読み込みが終わると上の区画が伸びるので、まだ見出しにいれば合わせ直す。
  useEffect(() => {
    if (!timelineLoading && headingRef.current !== null && document.activeElement === headingRef.current) {
      headingRef.current.scrollIntoView({ block: 'start' })
    }
  }, [timelineLoading])

  const sendAfterTimeline = useEffectEvent(() => {
    const next = afterTimeline.current
    afterTimeline.current = null
    if (next) send(next)
  })
  useEffect(() => {
    if (!timelineLoading) sendAfterTimeline()
  }, [timelineLoading])

  /** 読む要求の signal。部品を外したときと、30 秒で止める。 */
  const readSignal = () => anySignal([lifecycle.current.signal, timeoutSignal(INCIDENT_LLM_READ_TIMEOUT_MS)])

  /**
   * 不確かな状態を解く（見つけた・送り直す準備を選んだ）。探索の後の 1 回（`pending`）も取り消す（状態の写し
   * `uncertainByIdRef` は描画の後に替わるので、それに頼らない）。
   */
  const settleUncertain = (incidentId: string) => {
    const run = searchRuns.current[incidentId]
    if (run) run.pending = false
    updateUncertain(incidentId, () => null)
    removeUncertain(owner, incidentId)
  }

  /** インシデントごとの探す・読む要求の通し番号を進め、走っている印を立てる。`current` が偽なら古い要求。 */
  const beginRun = (id: string) => {
    const life = lifecycle.current.signal
    const run = searchRuns.current[id] ?? { seq: 0, running: false, pending: false }
    searchRuns.current[id] = run
    const seq = ++run.seq
    run.running = true
    setSearching(true)
    return { run, current: () => !life.aborted && run.seq === seq }
  }

  /** 要求の終わり。走っている間に生成が終わるはずの時刻が来ていたら、時刻の後として 1 回だけ探す。 */
  const endRun = (id: string, run: { running: boolean; pending: boolean }, current: () => boolean) => {
    if (!current()) return
    run.running = false
    setSearching(false)
    if (!run.pending) return
    run.pending = false
    const latest = uncertainByIdRef.current[id]
    if (latest) void search({ ...latest, passed: true })
  }

  /** 選んだ（見つけた）保存した文を読んで出し、不確かな状態を解く。`current` が偽なら（古い探索）何もしない。 */
  const open = async (target: Uncertain, id: number, current: () => boolean) => {
    const text = await getIncidentLlmText(target.incidentId, id, readSignal())
    if (!current()) return
    setResult({ text, dropped: null, recovered: true })
    settleUncertain(target.incidentId)
    focusNext.current = 'result'
  }

  /**
   * 応答が届かなかった生成の文を、保存した文の一覧から探す。条件の合う文が 1 件なら読んで出し、2 件以上なら選ばせる。
   * 探している間は選択を止めるので、結果は選んでいるインシデントのもの。
   */
  const search = async (target: Uncertain) => {
    const id = target.incidentId
    const { run, current } = beginRun(id)
    // 時刻を過ぎたかは、要求を出す前の時刻で決める（時刻の前に読んだ一覧の「無い」で、送り直す準備をさせない）。
    // `Date.now()` の比べを外しても今は同じ動き（X11）: 時刻の後に始まる探索は、時刻のタイマーが `passed` を立てた後か、
    // そのタイマーが始めたもの（探している間は手で始められない）。時計の飛びなどへの守りとして残す。
    const passed = target.passed || Date.now() >= target.deadline
    try {
      const matches = (await listIncidentLlmTexts(id, readSignal())).filter(isMatch(target)).sort(oldestFirst)
      if (!current()) return
      if (matches.length === 1) {
        try {
          await open(target, matches[0].id, current)
        } catch (err) {
          // 一覧は読めた。読めなかったのは見つけた文の本文（送り直す準備はさせない）。
          if (current()) {
            updateUncertain(id, () => ({
              note: `条件の合う文が 1 件見つかりましたが、読めませんでした。${incidentLlmReadErrorMessage(err)}`, emptyAfterDeadline: false,
            }))
          }
        }
      } else if (matches.length > 1) {
        updateUncertain(id, (now) => ({ matches, note: null, passed: now.passed || passed, emptyAfterDeadline: false }))
      } else {
        updateUncertain(id, (now) => ({
          matches: [], passed: now.passed || passed, emptyAfterDeadline: passed,
          note: passed ? 'まだ見つかりません。' : 'まだ見つかりません。サーバーで生成が続いているときは、少し待ってからもう一度確かめてください。',
        }))
      }
    } catch (err) {
      if (current()) {
        updateUncertain(id, () => ({ note: `保存した文の一覧を読めませんでした。${incidentLlmReadErrorMessage(err)}`, emptyAfterDeadline: false }))
      }
    } finally {
      endRun(id, run, current)
    }
  }

  /** 候補から選んだ文を読む。探す要求と同じく 1 本ずつにし、読んでいる間に時刻が来たら、読み終えてから探す。 */
  const pick = async (target: Uncertain, textId: number) => {
    const id = target.incidentId
    const { run, current } = beginRun(id)
    try {
      await open(target, textId, current)
    } catch (err) {
      if (current()) updateUncertain(id, () => ({ note: `保存した文を読めませんでした。${incidentLlmReadErrorMessage(err)}` }))
    } finally {
      endRun(id, run, current)
    }
  }

  /** 生成が終わるはずの時刻を過ぎて探しても無かったので、このインシデントで送る内容を作れるようにする（利用者が選ぶ）。 */
  const prepareAgain = () => {
    settleUncertain(choice.incidentId)
    focusNext.current = 'confirm'
  }

  /** プレビューを LLM に送る。送る前からあった文を控えておき、応答が届かなかったときに探す手掛かりにする。 */
  const generate = async () => {
    // 不確かの確かめを外しても今は同じ動き（X8）: 不確かな状態を作る・戻すときにプレビューを捨て、作り直しも止めるので、
    // 不確かなインシデントでは送るボタンが出ない。守りとして残す。
    if (!preview || sendingRef.current || choice.incidentId in uncertainById) return
    const incidentId = choice.incidentId
    const deadline = previewDeadline
    const signal = lifecycle.current.signal
    sendingRef.current = true
    setSending(true)
    setError(null)
    try {
      let before: Set<number>
      try {
        before = new Set((await listIncidentLlmTexts(incidentId, readSignal())).map((item) => item.id))
      } catch (err) {
        if (!signal.aborted) setError(`保存した文の一覧を読めないため、送りませんでした。${incidentLlmReadErrorMessage(err)}`)
        return
      }
      const sentAt = Date.now()
      const deadlineAt = sentAt + (timeoutSeconds + SERVER_MARGIN_SECONDS) * 1000
      // 送る直前に残す（送っている最中に画面が閉じられても、読み直したときに不確かとして戻す）。結果が確かなら消す。
      const persistent = saveUncertain(owner, incidentId, {
        sent_at: sentAt, deadline: deadlineAt, input_sha256: preview.input_sha256, kind: preview.kind,
        period_from: preview.period_from, period_to: preview.period_to, before: [...before],
      })
      try {
        const text = await generateIncidentLlmText(
          incidentId, { preview_id: preview.preview_id, input_sha256: preview.input_sha256 },
          anySignal([signal, timeoutSignal((timeoutSeconds + 60) * 1000)]),
        )
        removeUncertain(owner, incidentId)
        setPreview(null)
        setResult({ text, dropped: text.dropped_sentences, recovered: false })
        focusNext.current = 'result'
      } catch (err) {
        // 部品が外れた（読み直し・ログアウト）。応答は受け取れないので、残した値を次に選んだときに戻す。
        if (signal.aborted) return
        const failure = incidentLlmGenerateFailure(err)
        if (failure.outcome !== 'uncertain') removeUncertain(owner, incidentId)
        if (failure.outcome === 'keep') {
          // 送っている間は期限で消さないので、送り終えた時点で確かめ直す（期限切れのプレビューを送れる形で残さない）。
          if (Date.now() < deadline) {
            setError(failure.message)
            return
          }
          setPreview(null)
          setError(`${failure.message}プレビューの期限も切れました。「送る内容を確かめる」で作り直してください。`)
          focusNext.current = 'error'
          return
        }
        setPreview(null)
        if (failure.outcome === 'remake') {
          setError(failure.message)
          focusNext.current = 'error'
          if (err instanceof ApiError && err.errorCode === 'incident_gone') forgetIncident()
          return
        }
        const target: Uncertain = {
          incidentId, before, preview, actorUsername: authEnabled ? me.username : null,
          // 画面の時間切れ（設定＋60 秒）なら、もう時刻を過ぎているので待つ段は無い。
          sentAt, deadline: deadlineAt, persistent, restored: false, passed: Date.now() >= deadlineAt, emptyAfterDeadline: false,
          note: null, matches: [],
        }
        setUncertainById((all) => ({ ...all, [incidentId]: target }))
        focusNext.current = 'uncertain'
        void search(target)
      }
    } finally {
      sendingRef.current = false
      if (!signal.aborted) setSending(false)
    }
  }

  const vcenterName = (id: string) => vcenters.find((v) => v.id === id)?.name ?? id
  const matchList = (target: Uncertain, items: readonly IncidentLlmTextSummary[]) => (
    <ul className="timeline-llm-summary__matches">
      {items.map((item) => (
        <li key={item.id}>
          <button type="button" className="btn btn--gray" disabled={searching} onClick={() => void pick(target, item.id)}>
            {`この文を開く: 生成 ${formatIsoInTimeZone(item.generated_at, timeZone)}（${item.generated_by}）`}
          </button>
        </li>
      ))}
    </ul>
  )
  const listed: readonly LlmIncident[] = list?.items ?? []
  const options = given && !listed.some((item) => item.id === given.id) ? [given, ...listed] : listed
  const selected = options.find((item) => item.id === choice.incidentId)
  const over = preview !== null && preview.estimated_input_tokens > preview.max_input_tokens
  /** 送った後の案内をブラウザに残せるか（プレビューを受け取ったときに確かめる）。 */
  const persistable = useMemo(() => preview !== null && uncertainStorageWritable(owner), [preview, owner])
  const remaining = preview ? Math.max(0, Math.ceil((previewDeadline - now) / 60_000)) : 0
  const locked = sending || searching
  const status = sending ? 'LLM に送っています。' : result ? 'LLM の文を表示しました。'
    : retrying ? '混み合っていたため、やり直しを待っています。'
      : loading ? '送る内容を作っています。' : preview ? '送る内容を表示しました。' : ''
  const confirmHintId = `${headingId}-confirm-hint`

  return (
    <section className="timeline-records__frame timeline-llm-summary" aria-labelledby={headingId}>
      <h3 id={headingId} className="timeline-section-title" ref={headingRef} tabIndex={-1}>LLM で要約</h3>
      <p className="hint">
        {'インシデントに紐付けた記録と、その期間のタイムラインの手掛かりを匿名化して、LLM に送る内容を作り、確かめてから送ります。手掛かりには、紐付けていない対象の出来事も入ります。LLM の文は原因を断定するものではありません。'}
      </p>
      <div className="timeline-llm-summary__fields">
        {listError && <p className="error-banner" role="alert">{listError}</p>}
        {/* 一覧を読めなくても、詳細から渡されたインシデントがあれば、何を選んでいるかを見せる。 */}
        {(!listError || given) && (
          <label>インシデント
            <select value={choice.incidentId} disabled={(list === null && !given) || locked} aria-busy={list === null && !listError}
              onChange={(event) => choose({ incidentId: event.target.value })}>
              <option value="">
                {list === null ? (listError ? '選択してください' : '読み込み中…') : list.items.length === 0 ? 'インシデントはありません' : '選択してください'}
              </option>
              {options.map((item) => (
                <option key={item.id} value={item.id}>
                  {INCIDENT_STATUS_LABELS[item.status]}: {incidentChoiceLabel(item, timeZone)}
                </option>
              ))}
            </select>
          </label>
        )}
        <button type="button" className="btn btn--gray" disabled={locked} onClick={reloadList}>インシデントの一覧を読み直す</button>
        <label>種類
          <select value={choice.kind} disabled={locked} onChange={(event) => choose({ kind: event.target.value as IncidentLlmKind })}>
            {INCIDENT_LLM_KINDS.map((kind) => <option key={kind} value={kind}>{INCIDENT_LLM_KIND_LABELS[kind]}</option>)}
          </select>
        </label>
        <fieldset className="timeline-llm-summary__scope" disabled={locked}>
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
          新しい順に {list.items.length} 件まで出しています。それより古いインシデントは、インシデントの詳細から開くと選べます。
        </p>
      )}
      <div className="timeline-llm-summary__action">
        <button type="button" className="btn btn--filled" ref={confirmRef}
          disabled={loading || locked || timelineLoading || choice.incidentId === '' || uncertain !== null}
          aria-describedby={confirmHintId}
          onClick={() => {
            if (!loading && !sendingRef.current && !timelineLoading && !(choice.incidentId in uncertainById)) send(choice)
          }}>
          {retrying ? 'やり直しています…' : loading ? '作っています…' : '送る内容を確かめる'}
        </button>
        <p className="hint" id={confirmHintId}>
          {uncertain ? '前の生成が保存されたかが分かるまで、このインシデントでは送る内容を作れません（下の案内を見てください）。'
            : retrying ? '集計が混み合っていたため、少し待ってからもう一度作ります。'
              : timelineLoading
                ? 'タイムラインを読み込んでいる間は作れません（同じ集計の枠を使うため）。読み込みが終わると押せます。'
                : 'この操作では LLM に送りません。'}
        </p>
      </div>
      <p className="visually-hidden" role="status">{status}</p>
      {error && <p className="error-banner" role="alert" ref={errorRef} tabIndex={-1}>{error}</p>}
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
                ? `送っています。応答まで最大 ${timeoutSeconds + SERVER_MARGIN_SECONDS} 秒ほどかかります。この画面を離れても、サーバーでは生成が続き、文は保存されます（取り消せません）。${SAVED_NOTE}`
                : over
                  ? '見積もりの入力トークン数が上限を超えているため、送れません。減らし方は上の「見積もりの入力トークン数」を見てください。'
                  : `上の「LLM に送る内容」を LLM に送ります。対応表は送りません。送った後は取り消せません。送るたびに LLM の費用がかかります。プレビューの残りは約 ${remaining} 分です。${
                    persistable ? '' : 'この画面では送った後の案内をブラウザに残せないため、送った後にページを読み直すと案内が消え、二重に送ることがあります。'}`}
            </p>
          </div>
        </>
      )}
      {uncertain && (
        <div className="timeline-llm-summary__uncertain" role="alert" ref={uncertainRef} tabIndex={-1}>
          <p>
            {uncertain.restored
              ? '前に送った生成は、応答を受け取る前にこの画面が閉じられたか、応答が届かなかったため、生成できたかは分かりません。'
              : '応答が届かなかったため、生成できたかは分かりません。'}
            {uncertain.passed
              ? 'サーバーの生成が終わるはずの時刻を過ぎました。'
              : `サーバーでは LLM への要求が続いていることがあり、送ってから最大 ${timeoutSeconds + SERVER_MARGIN_SECONDS} 秒ほどで文が保存されることがあります。`}
            {'二重に送らないよう、保存されたかが分かるまで、このインシデントでは送る内容を作れません。保存した文を探して確かめてください。'}
          </p>
          {!uncertain.persistent && <p>ページを読み直すとこの案内は消えます。その後に送ると二重に送ることがあります。</p>}
          {uncertain.note && <p>{uncertain.note}</p>}
          {uncertain.matches.length > 1 && (
            <>
              <p>{`条件の合う文が ${uncertain.matches.length} 件あります。どれが今回の文かは分かりません（古い順に出します）。`}</p>
              <p><SavedTextsLink incidentId={uncertain.incidentId} /></p>
              {matchList(uncertain, uncertain.matches.slice(0, MATCHES_SHOWN))}
              {uncertain.matches.length > MATCHES_SHOWN && (
                <details className="timeline-llm-summary__more">
                  <summary>{`ほか ${uncertain.matches.length - MATCHES_SHOWN} 件`}</summary>
                  {matchList(uncertain, uncertain.matches.slice(MATCHES_SHOWN))}
                </details>
              )}
            </>
          )}
          <div className="timeline-llm-summary__uncertain-actions">
            <button type="button" className="btn btn--gray" disabled={searching} onClick={() => void search(uncertain)}>
              {searching ? '探しています…' : '保存されたかを確かめる'}
            </button>
            <button type="button" className="btn btn--gray" disabled={searching || !uncertain.emptyAfterDeadline} onClick={prepareAgain}>
              見つからないので、もう一度送る準備をする
            </button>
          </div>
          <p className="hint">
            {uncertain.emptyAfterDeadline
              ? '送る準備をして送ると、もう一度 LLM に送ることになり、前の要求がサーバーで処理されていた場合は、LLM の費用と回数の枠（チャットと同じ 1 分あたりの枠）を 2 回分使うことがあります。'
              : '生成が終わるはずの時刻を過ぎてから探して見つからなかったときに、もう一度送る準備ができます。送るともう一度 LLM に送ることになり、LLM の費用と回数の枠を 2 回分使うことがあります。'}
          </p>
        </div>
      )}
      {result && (
        <>
          {result.recovered && (
            <p className="hint">
              {authEnabled ? '応答は届きませんでしたが、保存した文が見つかりました。'
                : '応答は届きませんでしたが、保存した文が見つかりました。送ったものと同じ内容から作られた文です（認証が無効なので、だれが送った文かは見分けていません）。'}
            </p>
          )}
          <LlmResult text={result.text} dropped={result.dropped} timeZone={timeZone} headingRef={resultHeading} />
          <p className="hint">{`この文は保存しました。${SAVED_NOTE}`}</p>
          <p><SavedTextsLink incidentId={result.text.incident_id} /></p>
        </>
      )}
    </section>
  )
}
