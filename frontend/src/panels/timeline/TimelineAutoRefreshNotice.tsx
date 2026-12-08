import { autoRefreshNoticeText, type BackgroundUpdate } from './autoRefresh'

/**
 * 自動更新の知らせ（Issue #547）。画面の下に重ねて置き（レイアウトを押し下げない）、スクロールしていても見える。
 *
 * - 調査の途中で一覧を書き換えなかったときは「新しい出来事が N 件あります」のボタンを出し、押すと読み直す。
 * - 裏の読み直しに失敗したときは、前の結果のままであることを控えめに知らせる（alert にしない）。
 *
 * ライブ領域は常に置き、文が替わったときだけ読み上げる（同じ件数を繰り返し読み上げない）。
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
  return (
    <section className="timeline-auto-refresh" aria-label="自動更新の知らせ" aria-live="polite">
      {active && text && (
        <button type="button" className="btn btn--filled timeline-auto-refresh__notice" onClick={onReload}>
          {text}<span className="timeline-auto-refresh__action">（押すと読み直します）</span>
        </button>
      )}
      {active && !text && failed && (
        <p className="timeline-auto-refresh__failed">
          <span>自動更新に失敗しました。表示は{loadedAt ? ` ${loadedAt} ` : ''}時点の結果のままです。</span>
          <button type="button" className="btn btn--gray" onClick={onReload}>今すぐ読み直す</button>
        </p>
      )}
    </section>
  )
}
