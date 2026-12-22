import './SavedLlmTexts.css'

import { memo, useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../../api'
import {
  getIncidentLlmText, INCIDENT_LLM_OLD_SERVER, INCIDENT_LLM_READ_TIMEOUT_MS, incidentLlmReadErrorMessage,
  listIncidentLlmTextsAcross,
} from '../../api/incidentLlmTexts'
import type { IncidentLlmText, IncidentLlmTextAcrossItem } from '../../api/schemas/incidentLlmTexts'
import { ListState } from '../../components/ListState'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import { incidentHash } from '../../routing/incidentHash'
import { anySignal, timeoutSignal } from '../../utils/abortSignals'
import { INCIDENT_LLM_KIND_LABELS, INCIDENT_STATUS_BADGES, INCIDENT_STATUS_LABELS } from '../incidents/incidentLabels'
import { LlmResult } from '../timeline/LlmResult'

const readSignal = (signal: AbortSignal) => anySignal([signal, timeoutSignal(INCIDENT_LLM_READ_TIMEOUT_MS)])

const textErrorMessage = (error: unknown) => error instanceof ApiError && error.status === 404
  ? 'この文は見つかりません。削除された可能性があります。「一覧を読み直す」で確かめてください。'
  : incidentLlmReadErrorMessage(error)

/** 続きの失敗の文。カーソルを断られた（422）ときは、同じカーソルで押し直しても直らないので、読み直しを案内する。 */
const moreErrorMessage = (error: unknown) => error instanceof ApiError && error.status === 422
  ? 'この続きは読めなくなりました。「一覧を読み直す」で先頭から読み直してください。'
  : incidentLlmReadErrorMessage(error)

/** 一覧の 1 行。開いたときに本文を読む。開閉と本文は行が持つので、一覧を読み直しても、残っている行は開いたままになる。 */
function SavedLlmTextRow({ item, timeZone, toggleId }: { item: IncidentLlmTextAcrossItem; timeZone: string; toggleId: string }) {
  const regionId = useId()
  const [open, setOpen] = useState(false)
  /** 保存した文は書き換わらないので、一度読んだら閉じても持ち続ける。 */
  const [text, setText] = useState<IncidentLlmText | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const request = useRef<AbortController | null>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const retryButton = useRef<HTMLButtonElement>(null)
  /**
   * 再試行で読めると「再試行」のボタンが消えるので、読み上げの位置を文の見出しへ移す。応答が届いたときに、まだその
   * ボタンにフォーカスがあるときだけ移す（待つ間に移った入力欄などから奪わない）。
   */
  const focusHeading = useRef(false)
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    if (!text || !focusHeading.current) return
    focusHeading.current = false
    heading.current?.focus()
  }, [text])

  const read = async () => {
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    try {
      const data = await getIncidentLlmText(item.incident_id, item.id, readSignal(controller.signal))
      if (controller.signal.aborted) return
      focusHeading.current = retryButton.current !== null && document.activeElement === retryButton.current
      setText(data)
      setError(null)
    } catch (err) {
      if (controller.signal.aborted) return
      setError(textErrorMessage(err))
    }
    setLoading(false)
  }

  const toggle = () => {
    if (open) {
      request.current?.abort()
      setLoading(false)
      setError(null)
      setOpen(false)
      return
    }
    setOpen(true)
    if (!text) void read()
  }

  const time = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  const kind = INCIDENT_LLM_KIND_LABELS[item.kind]
  const shortId = item.incident_id.slice(0, 8)
  const action = open ? '文を閉じる' : '文を開く'
  return (
    <li className="saved-llm-texts__row">
      <div className="saved-llm-texts__row-head">
        <div className="saved-llm-texts__info">
          <p className="saved-llm-texts__title">
            <strong>{kind}</strong>{' '}
            <a className="timeline-link" href={incidentHash(item.incident_id)} title="インシデントの詳細を開きます">
              {item.incident_title}（ID {shortId}）
            </a>{' '}
            <span className={INCIDENT_STATUS_BADGES[item.incident_status]}>{INCIDENT_STATUS_LABELS[item.incident_status]}</span>
          </p>
          <p className="hint saved-llm-texts__meta">生成: {time(item.generated_at)}（{item.generated_by}）</p>
          <p className="hint saved-llm-texts__meta">期間: {time(item.period_from)} ～ {time(item.period_to)}</p>
        </div>
        <button
          id={toggleId}
          type="button"
          className="btn btn--gray"
          aria-expanded={open}
          aria-controls={open ? regionId : undefined}
          aria-label={`${action}: ${kind}・${item.incident_title}（ID ${shortId}）・生成 ${time(item.generated_at)}`}
          onClick={toggle}
        >
          {action}
        </button>
      </div>
      {open && (
        <div id={regionId} aria-busy={loading ? 'true' : undefined}>
          {error !== null && (
            <div className="error-banner" role="alert">
              <p>文を取得できませんでした。{error}</p>
              <button
                ref={retryButton}
                type="button"
                className="btn btn--gray"
                aria-disabled={loading ? 'true' : undefined}
                onClick={() => { if (!loading) void read() }}
              >
                {loading ? '文を読み込み中…' : '文の取得を再試行'}
              </button>
            </div>
          )}
          {loading && error === null && <p className="hint">文を読み込み中…</p>}
          {text && <LlmResult text={text} dropped={null} timeZone={timeZone} headingRef={heading} />}
        </div>
      )}
      <p className="visually-hidden" role="status">{open && text ? '文を表示しました。' : ''}</p>
    </li>
  )
}

/** 一覧の表示中の分。`unsupported` は、経路の無い古いサーバー（404）。 */
type Loaded = { items: IncidentLlmTextAcrossItem[]; next: string | null; unsupported: boolean }
const EMPTY: Loaded = { items: [], next: null, unsupported: false }

/**
 * チャットのタブの「保存した要約」（Issue #555 の PR G）。LLM が作って保存した文を、インシデントをまたいで新しい順に出す。
 *
 * - 機能の設定（`incident_llm_summary_enabled`）と LLM の設定は見ない。保存済みの行があれば出し、0 件なら区画ごと出さない
 *   （計画書 7.2）。最初の応答までも出さない（0 件の環境で、読み込み中の表示が出てすぐ消えるのを避ける）。
 * - 一度出した区画は、読み直して 0 件になっても残して空の文を出す（押したボタンごと消して、フォーカスを失わせない）。
 * - 下書きを 1 文字打つたびに `ChatPanel` が描き直すので、`memo` で行の描き直しを止める。
 * - 読み直しは、読み足した分と同じ件数まで先頭から取り直す（タブを往復しても、一覧に残っている行の開いた文を失わない）。
 */
export const SavedLlmTexts = memo(function SavedLlmTexts({ active, timeZone }: { active: boolean; timeZone: string }) {
  const baseId = useId()
  const headingId = `${baseId}-heading`
  const toggleId = (id: number) => `${baseId}-toggle-${id}`
  const [loaded, setLoaded] = useState<Loaded>(EMPTY)
  const { items, next } = loaded
  const [more, setMore] = useState<{ loading: boolean; error: string | null }>({ loading: false, error: null })
  const [announce, setAnnounce] = useState('')
  const moreRequest = useRef<AbortController | null>(null)
  const moreButton = useRef<HTMLButtonElement>(null)
  /** 「続きを読み込む」が消えたときに、フォーカスを移す先の要素の ID。 */
  const focusNext = useRef<string | null>(null)
  useEffect(() => () => moreRequest.current?.abort(), [])
  useEffect(() => {
    if (focusNext.current === null) return
    const id = focusNext.current
    focusNext.current = null
    document.getElementById(id)?.focus()
  }, [loaded])

  /** 「一覧を読み直す」を押した。次の取得が受け取り、読めたら知らせる（タブに戻ったときの自動の読み直しでは知らせない）。 */
  const announceReload = useRef(false)

  const list = useListLoad<Loaded & { announce: boolean }>(
    active
      ? {
          key: 'saved-llm-texts',
          fetch: async (signal) => {
            // 読み直しの間に続きの応答を足さない（読み直した一覧に、古い続きが重なる）。
            const announce = announceReload.current
            announceReload.current = false
            moreRequest.current?.abort()
            setMore({ loading: false, error: null })
            const read: IncidentLlmTextAcrossItem[] = []
            let cursor: string | null = null
            try {
              do {
                const page = await listIncidentLlmTextsAcross(cursor, readSignal(signal))
                if (page === null) return { ...EMPTY, unsupported: true, announce: false }
                read.push(...page.items)
                cursor = page.next_cursor
              } while (cursor !== null && read.length < items.length)
            } catch (err) {
              throw new Error(incidentLlmReadErrorMessage(err), { cause: err })
            }
            return { items: read, next: cursor, unsupported: false, announce }
          },
        }
      : null,
    {
      onData: ({ announce: tell, ...data }) => {
        setLoaded(data)
        setAnnounce(tell ? `一覧を読み直しました（${data.items.length} 件）。` : '')
      },
      onClear: () => setLoaded(EMPTY),
    },
  )
  const reloading = list.retrying || list.status === 'loading'

  const loadMore = async () => {
    if (next === null || more.loading || reloading) return
    const controller = new AbortController()
    moreRequest.current = controller
    setMore({ loading: true, error: null })
    setAnnounce('')
    try {
      const page = await listIncidentLlmTextsAcross(next, readSignal(controller.signal))
      if (controller.signal.aborted) return
      if (page === null) throw new Error(INCIDENT_LLM_OLD_SERVER)
      if (page.next_cursor === null && document.activeElement === moreButton.current) {
        focusNext.current = page.items.length > 0 ? toggleId(page.items[0].id) : headingId
      }
      setLoaded({ items: [...items, ...page.items], next: page.next_cursor, unsupported: false })
      setMore({ loading: false, error: null })
      setAnnounce(`${page.items.length} 件を読み足しました（表示中 ${items.length + page.items.length} 件）。`)
    } catch (err) {
      if (controller.signal.aborted) return
      setMore({ loading: false, error: moreErrorMessage(err) })
    }
  }

  const [shown, setShown] = useState(false)
  if (!shown && (items.length > 0 || list.status === 'error')) setShown(true)
  if (!shown) return null

  return (
    <section className="saved-llm-texts" aria-labelledby={headingId}>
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
            void list.retry()
          }}
        >
          {reloading ? '一覧を読み込み中…' : '一覧を読み直す'}
        </button>
      </div>
      <p className="hint">
        タイムラインの「LLM で要約」で作り、サーバーに保存した文です。上の会話とは別で、チャットの送信には含めません。
      </p>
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
            <SavedLlmTextRow key={item.id} item={item} timeZone={timeZone} toggleId={toggleId(item.id)} />
          ))}
        </ul>
        {more.error !== null && (
          <p className="error-banner" role="alert">
            続きを取得できませんでした。{more.error} 表示中は新しい順の {items.length} 件です。
          </p>
        )}
        {next !== null && (
          <>
            <button
              ref={moreButton}
              type="button"
              className="btn btn--gray"
              aria-disabled={more.loading || reloading ? 'true' : undefined}
              onClick={() => void loadMore()}
            >
              {more.loading ? '続きを読み込み中…' : '続きを読み込む'}
            </button>
            <p className="hint">新しい順に {items.length} 件を表示しています（続きがあります）。</p>
          </>
        )}
      </ListState>
      <p className="visually-hidden" role="status">{announce}</p>
    </section>
  )
})
