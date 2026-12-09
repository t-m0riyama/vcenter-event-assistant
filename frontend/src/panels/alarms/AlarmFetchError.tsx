import '../../components/ListState.css'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'

/**
 * アラーム・実行中のタスクの取得の失敗（``useAlarmRequest`` の ``error``）。
 *
 * - 前の結果が残っている（取り直しの失敗）ときは、前の結果の上に「更新に失敗しました（<最後に成功した時刻> の結果を
 *   表示しています）。」と出す。前の結果が無い（最初の読み込みの失敗）ときは「<名詞>を取得できませんでした。」と出す。
 * - どちらも「再試行」を置く。同じ画面に並ぶので、ボタンの名前は「<名詞>を再試行」にする（frontend.md の ``retryLabel``）。
 */
export function AlarmFetchError({ noun, failedText = `${noun}を取得できませんでした。`, hasData, lastSuccessAt, refreshing, onRetry }: {
  /** 区画の名前。「再試行」のボタンの名前に使う */
  noun: string
  /** 最初の読み込みの失敗の文（既定は「<名詞>を取得できませんでした。」） */
  failedText?: string
  hasData: boolean
  lastSuccessAt: string | null
  refreshing: boolean
  onRetry: () => void
}) {
  const { timeZone } = useTimeZone()
  const text = hasData
    ? `更新に失敗しました（${lastSuccessAt ? formatIsoInTimeZone(lastSuccessAt, timeZone) : '前回'} の結果を表示しています）。`
    : failedText
  return (
    // role="alert" は付けない。タイムラインでは本体の失敗の帯と同時に出るので、知らせを重ねない（改修の前の <p> と同じ）
    <div className="error-banner list-state__error">
      <p className="list-state__error-text">{text}</p>
      <button
        type="button"
        className="btn btn--gray"
        aria-disabled={refreshing ? 'true' : undefined}
        aria-label={refreshing ? `${noun}を再試行中…` : `${noun}を再試行`}
        onClick={() => { if (!refreshing) onRetry() }}
      >
        {refreshing ? '再試行中…' : '再試行'}
      </button>
    </div>
  )
}
