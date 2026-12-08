import { useLayoutEffect, useRef } from 'react'

import { autoRefreshNoticeText, type BackgroundUpdate } from './autoRefresh'

/** 知らせが占める高さ（画面の下端から知らせの上端まで＋余白）を、パネルの CSS 変数に書く。 */
const SPACE_PROPERTY = '--timeline-auto-refresh-space'

/**
 * 自動更新の知らせ（Issue #547）。画面の下に重ねて置き（レイアウトを押し下げない）、スクロールしていても見える。
 *
 * - 調査の途中で一覧を書き換えなかったときは「新しい出来事が N 件あります。」と「今すぐ読み直す」を出す。
 * - 裏の読み直しに失敗したときは、前の結果のままであることを控えめに知らせる（alert にしない）。
 *
 * ライブ領域は常に置き、文が替わったときだけ読み上げる（同じ件数を繰り返し読み上げない）。中身の区画
 * （ランドマーク）は知らせるときだけ出す。知らせを出している間は、パネル（と作業台の列）の下に知らせの高さぶんの
 * 余白を付け、最後までスクロールしても末尾の行や操作が知らせに隠れないようにする（余白は内容の後ろに足すので、
 * 付けてもスクロールの位置は動かない）。
 * 非表示のタブ（`active` が偽）では中身を出さない（パネルはマウントされたままで、固定の位置がほかのタブに漏れるため）。
 */
export function TimelineAutoRefreshNotice({ active, update, failed, loadedAt, onReload }: {
  active: boolean
  update: BackgroundUpdate | null
  failed: boolean
  /** 表示中の結果を読み込んだ時刻（表示用に整えた文字列）。 */
  loadedAt: string | null
  onReload: () => void
}) {
  const text = update ? autoRefreshNoticeText(update) : null
  const content = !active ? null : text ? 'update' : failed ? 'failed' : null
  const liveRef = useRef<HTMLDivElement>(null)
  const boxRef = useRef<HTMLElement>(null)

  useLayoutEffect(() => {
    const panel = liveRef.current?.closest<HTMLElement>('.timeline-panel')
    const box = boxRef.current
    if (!panel) return
    if (!box) {
      panel.style.removeProperty(SPACE_PROPERTY)
      return
    }
    const measure = () => {
      const space = Math.max(0, window.innerHeight - box.getBoundingClientRect().top)
      panel.style.setProperty(SPACE_PROPERTY, `${Math.ceil(space)}px`)
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(box)
    window.addEventListener('resize', measure)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', measure)
      panel.style.removeProperty(SPACE_PROPERTY)
    }
  }, [content])

  return (
    <div ref={liveRef} className="timeline-auto-refresh" aria-live="polite">
      {content && (
        <section
          ref={boxRef}
          className={`timeline-auto-refresh__box timeline-auto-refresh__box--${content}`}
          aria-label="自動更新の知らせ"
        >
          <p className="timeline-auto-refresh__text">
            {content === 'update'
              ? `${text}。`
              : `自動更新に失敗しました。表示は${loadedAt ? ` ${loadedAt} ` : ''}時点の結果のままです。`}
          </p>
          <button
            type="button"
            className={content === 'update'
              ? 'btn btn--filled timeline-auto-refresh__button'
              : 'btn btn--gray timeline-auto-refresh__button'}
            onClick={onReload}
          >
            今すぐ読み直す
          </button>
        </section>
      )}
    </div>
  )
}
