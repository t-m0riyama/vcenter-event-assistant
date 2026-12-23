import './SavedLlmTextRow.css'

import { type ReactNode, useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { getIncidentLlmText, incidentLlmReadErrorMessage, incidentLlmReadSignal } from '../../api/incidentLlmTexts'
import type { IncidentLlmText, IncidentLlmTextSummary } from '../../api/schemas/incidentLlmTexts'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { LlmResult, type LlmResultProps } from '../timeline/LlmResult'
import { INCIDENT_LLM_KIND_LABELS } from './incidentLabels'

const textErrorMessage = (error: unknown) => error instanceof ApiError && error.status === 404
  ? 'この文は見つかりません。削除された可能性があります。「一覧を読み直す」で確かめてください。'
  : incidentLlmReadErrorMessage(error)

/**
 * 「保存した要約」の 1 行。開いたときに本文を読む。開閉と本文は行が持つので、一覧を読み直しても、残っている行は開いた
 * ままになる。チャットのタブ（インシデントをまたぐ一覧）と、インシデントの詳細で使う。
 */
export function SavedLlmTextRow({ item, timeZone, toggleId, context, children, actions, result }: {
  item: IncidentLlmTextSummary
  timeZone: string
  toggleId: string
  /** 行の操作の名前に足す、どのインシデントの文か（1 つのインシデントの一覧では要らない）。 */
  context?: string
  /** 種類の横に出すもの。 */
  children?: ReactNode
  /** 開閉のボタンに並べる操作。 */
  actions?: ReactNode
  /** 開いた文の出し方（根拠のリンクなど）。 */
  result?: Pick<LlmResultProps, 'renderEvidence' | 'evidenceHint' | 'sectionActions'>
}) {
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
      const data = await getIncidentLlmText(item.incident_id, item.id, incidentLlmReadSignal(controller.signal))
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
  const action = open ? '文を閉じる' : '文を開く'
  return (
    <li className="saved-llm-texts__row">
      <div className="saved-llm-texts__row-head">
        <div className="saved-llm-texts__info">
          <p className="saved-llm-texts__title">
            <strong>{kind}</strong>{children !== undefined && <>{' '}{children}</>}
          </p>
          <p className="hint saved-llm-texts__meta">生成: {time(item.generated_at)}（{item.generated_by}）</p>
          <p className="hint saved-llm-texts__meta">期間: {time(item.period_from)} ～ {time(item.period_to)}</p>
        </div>
        <div className="saved-llm-texts__actions">
          <button
            id={toggleId}
            type="button"
            className="btn btn--gray"
            aria-expanded={open}
            aria-controls={open ? regionId : undefined}
            aria-label={`${action}: ${[kind, context, `生成 ${time(item.generated_at)}（${item.generated_by}）`].filter(Boolean).join('・')}`}
            onClick={toggle}
          >
            {action}
          </button>
          {actions}
        </div>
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
          {text && <LlmResult text={text} dropped={null} timeZone={timeZone} headingRef={heading} {...result} />}
        </div>
      )}
      <p className="visually-hidden" role="status">{open && text ? '文を表示しました。' : ''}</p>
    </li>
  )
}
