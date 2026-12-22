import { useEffect, useRef, type ReactNode, type RefObject } from 'react'
import './ListState.css'
import { formatIsoInTimeZone } from '../datetime/formatIsoInTimeZone'
import type { ListLoad } from '../hooks/useListLoad'

type Props = {
  /** ``useListLoad`` の戻り値 */
  list: Pick<ListLoad, 'status' | 'listError' | 'fetchedAt' | 'retrying' | 'retry'>
  /** 失敗の文の主語（「イベントを取得できませんでした。」の「イベント」） */
  noun: string
  /** 表示できる行があるか（失敗しても同じ条件の一覧は残す） */
  hasRows: boolean
  /** 残した一覧の取得時刻を出すタイムゾーン */
  timeZone: string
  /** 取得できて 0 件のときの文 */
  empty: ReactNode
  /** 入力の誤りで取得していないときの文 */
  invalid?: ReactNode
  /** 容器に足すクラス */
  className?: string
  /**
   * 失敗を ``role="alert"`` で知らせるか（既定は知らせる）。同じ画面の上の帯が同じ失敗を既に知らせているときは
   * ``false`` にして、理由と「再試行」だけを出す（alert を重ねない）。
   */
  announceError?: boolean
  /** 「再試行」のボタンの名前（同じ画面に再試行が並ぶとき、どれのものか分かるようにする。既定は見た目の文字のまま） */
  retryLabel?: string
  /** 容器（フォーカスを受けられる）。画面が一覧へフォーカスを移すときに渡す。 */
  containerRef?: RefObject<HTMLDivElement | null>
  /** 行があるときに出す一覧（表など） */
  children: ReactNode
}

/**
 * 一覧の読み込み中・取得の失敗・再試行・空の表示（Issue #500・#501 の規則）。
 *
 * - 読み込み中は容器に ``aria-busy`` を付け、行が無ければスケルトンを出す（「0 件」や空の文は出さない）。
 * - 失敗は一覧の位置に理由と「再試行」を出す。残した一覧があれば取得時刻を添える。
 * - 再試行で回復したら、消えたボタンの代わりに容器へフォーカスを移す。失敗したままならボタンに残す。
 */
export function ListState({ list, noun, hasRows, timeZone, empty, invalid = '期間を直すと一覧を表示します。', className, announceError = true, retryLabel, containerRef: givenRef, children }: Props) {
  const { status, listError, fetchedAt, retrying, retry } = list
  const loading = status === 'loading'
  const failed = status === 'error'

  const ownRef = useRef<HTMLDivElement>(null)
  const containerRef = givenRef ?? ownRef
  const retryButtonRef = useRef<HTMLButtonElement>(null)
  const retryFocusRef = useRef(false)
  useEffect(() => {
    if (retrying || !retryFocusRef.current) return
    retryFocusRef.current = false
    if (status === 'ready') containerRef.current?.focus()
    else if (status === 'error' && (!document.activeElement || document.activeElement === document.body)) {
      // ボタンが一度消えて出直した（ページの補正の後の失敗など）。出直したボタンへ戻す
      retryButtonRef.current?.focus()
    }
  }, [retrying, status, containerRef])

  return (
    <div
      ref={containerRef}
      tabIndex={-1}
      className={className ? `list-state ${className}` : 'list-state'}
      aria-busy={loading ? 'true' : undefined}
    >
      {failed && (
        <div className="error-banner list-state__error" role={announceError ? 'alert' : undefined}>
          <p className="list-state__error-text">
            {noun}を取得できませんでした。{listError}
            {hasRows && fetchedAt
              ? ` 表示中の一覧は ${formatIsoInTimeZone(fetchedAt, timeZone)} に取得したものです。`
              : null}
          </p>
          <button
            ref={retryButtonRef}
            type="button"
            className="btn btn--gray"
            aria-disabled={retrying ? 'true' : undefined}
            aria-label={retryLabel ? (retrying ? `${retryLabel}中…` : retryLabel) : undefined}
            onClick={() => {
              if (retrying) return
              retryFocusRef.current = true
              void retry()
            }}
          >
            {retrying ? '再試行中…' : '再試行'}
          </button>
        </div>
      )}
      {hasRows ? (
        children
      ) : loading ? (
        <div className="list-state__skeleton" aria-hidden="true">
          <div className="skeleton list-state__skeleton-row" />
          <div className="skeleton list-state__skeleton-row" />
          <div className="skeleton list-state__skeleton-row" />
        </div>
      ) : failed ? null : status === 'invalid' ? (
        <p className="table-empty">{invalid}</p>
      ) : (
        <p className="table-empty">{empty}</p>
      )}
    </div>
  )
}
