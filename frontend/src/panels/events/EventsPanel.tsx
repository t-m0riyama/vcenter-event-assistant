import { Fragment, useCallback, useEffect, useMemo, useRef } from 'react'
import './EventsPanel.css'

import { logsAroundEvent } from '../../routing/correlationRange'
import type { EventRow } from '../../api/schemas'
import {
  formatIsoInTimeZone,
} from '../../datetime/formatIsoInTimeZone'
import { ZonedRangeFields } from '../../datetime/ZonedRangeFields'
import { EVENT_PAGE_SIZES } from '../../events/constants'
import { EventTypeGuideBody } from '../../events/EventTypeGuideBody'
import { shouldHighlightEventRowForAction } from '../../events/eventTypeGuideHighlight'
import { summarizeEventTextFilters } from '../../events/eventFilterSummary'
import { ScoreBadge, SeverityBadge } from '../../components/badges'
import { Pagination } from '../../components/Pagination'
import { TimelineLink } from '../../components/TimelineLink'
import { useEventsPanelController } from '../../hooks/useEventsPanelController'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { useAutoRefreshPreferences } from '../../preferences/useAutoRefreshPreferences'
import { asArray } from '../../utils/asArray'
import { IncidentLinkButton, IncidentLinkDialogProvider } from '../incidents/IncidentLinkDialog'
import { useAuth } from '../../auth/useAuth'

/** イベント一覧パネル（フィルタ・ページング・詳細・CSV export）。 */
/**
 * `vim.event.HostConnectionLostEvent` のような種別を、点の後で折り返せるようにする（Issue #508）。
 * 文字は変えない（`<wbr>` は文字を足さない）ので、選んで写す・読み上げる内容は元のまま。
 */
function withDotBreaks(text: string) {
  const parts = text.split('.')
  return parts.map((part, index) => (
    <Fragment key={index}>
      {part}
      {index < parts.length - 1 && (
        <>
          .<wbr />
        </>
      )}
    </Fragment>
  ))
}

export function EventsPanel({ onError, active = true }: { onError: (e: string | null) => void; active?: boolean }) {
  const canEditComment = useAuth().hasRole('operator')
  const c = useEventsPanelController(onError)
  const { load: reloadEvents } = c
  const { autoRefreshEnabled, autoRefreshIntervalMinutes } = useAutoRefreshPreferences()
  const intervalMs = useMemo(
    () => autoRefreshIntervalMinutes * 60_000,
    [autoRefreshIntervalMinutes],
  )
  const onAutoRefresh = useCallback(() => {
    void reloadEvents({ background: true })
  }, [reloadEvents])
  useIntervalWhenEnabled(autoRefreshEnabled, intervalMs, onAutoRefresh)

  // 失敗したままタブを離れて戻ったら取り直す（開き直した瞬間だけ。失敗のたびに繰り返さない）
  const { status, retry, retrying, reloadIfFailed } = c
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) reloadIfFailed()
    wasActiveRef.current = active
  }, [active, reloadIfFailed])

  // 再試行で回復したら、消えたボタンの代わりに一覧へフォーカスを移す（失敗したままならボタンに残る）
  const listRef = useRef<HTMLDivElement>(null)
  const retryButtonRef = useRef<HTMLButtonElement>(null)
  const retryFocusRef = useRef(false)
  useEffect(() => {
    if (retrying || !retryFocusRef.current) return
    retryFocusRef.current = false
    if (status === 'ready') listRef.current?.focus()
    else if (status === 'error' && (!document.activeElement || document.activeElement === document.body)) {
      // ボタンが一度消えて出直した（ページの補正の後の失敗など）。出直したボタンへ戻す
      retryButtonRef.current?.focus()
    }
  }, [retrying, status])

  const rows = asArray<EventRow>(c.rows)
  const loading = status === 'loading'
  const failed = status === 'error'
  const countUnknown = failed || status === 'invalid'

  return (
    <IncidentLinkDialogProvider active={active} className="panel">
      <div className="toolbar">
        <label>vCenter<select value={c.vcenterId} onChange={(e) => { c.setVcenterId(e.target.value); c.setPage(1) }}><option value="">すべて</option>{c.vcenters.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}</select></label>
        <label>
          最小スコア
          <input
            type="number"
            inputMode="numeric"
            min={0}
            max={100}
            step={1}
            className="toolbar__input--short"
            value={c.minScore}
            onChange={(e) => {
              c.setMinScore(e.target.value)
              c.setPage(1)
            }}
            placeholder="例: 40"
          />
        </label>
        <label>
          表示件数
          <select
            value={c.pageSize}
            onChange={(e) => {
              c.setPageSize(Number(e.target.value) as (typeof EVENT_PAGE_SIZES)[number])
              c.setPage(1)
            }}
          >
            {EVENT_PAGE_SIZES.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <Pagination
          position="top"
          total={c.total}
          start={c.start}
          end={c.end}
          canPrev={c.canPrev}
          canNext={c.canNext}
          loading={loading}
          totalUnknown={countUnknown}
          onPrev={() => c.setPage((p) => Math.max(1, p - 1))}
          onNext={() => c.setPage((p) => p + 1)}
        />
        <button
          type="button"
          className="btn btn--gray"
          disabled={c.exporting || c.total === 0 || status !== 'ready'}
          onClick={() => void c.downloadCsv()}
        >
          {c.exporting ? '出力中…' : 'CSV をダウンロード'}
        </button>
        <details className="toolbar__filters-details">
          <summary className="toolbar__filters-summary">
            <span className="toolbar__filters-summary__title">絞り込み条件</span>
            <span className="toolbar__filters-summary__preview">
              {summarizeEventTextFilters(
                c.filterEventType,
                c.filterSeverity,
                c.filterMessage,
                c.filterComment,
              )}
            </span>
          </summary>
          <p className="hint toolbar__filters-hint">
            表示期間は「設定 → 一般」のタイムゾーン上の壁時計です。未入力の端は制限なし。日付だけ選んだ場合は、開始は
            0:00・終了は 23:59 として扱います。クイックで直近の範囲を入れられます。
          </p>
          <ZonedRangeFields
            value={c.rangeParts}
            onChange={(next) => {
              c.setRangeParts(next)
              c.setPage(1)
            }}
          />
          <div className="toolbar__filters" aria-label="イベントの絞り込み（種別・重大度・メッセージ・コメント）">
            <label>
              種別（含む）
              <input
                value={c.filterEventType}
                onChange={(e) => {
                  c.setFilterEventType(e.target.value)
                  c.setPage(1)
                }}
                placeholder="部分一致"
                autoComplete="off"
              />
            </label>
            <label>
              重大度（含む）
              <input
                value={c.filterSeverity}
                onChange={(e) => {
                  c.setFilterSeverity(e.target.value)
                  c.setPage(1)
                }}
                placeholder="部分一致"
                autoComplete="off"
              />
            </label>
            <label>
              メッセージ（含む）
              <input
                value={c.filterMessage}
                onChange={(e) => {
                  c.setFilterMessage(e.target.value)
                  c.setPage(1)
                }}
                placeholder="部分一致"
                autoComplete="off"
              />
            </label>
            <label>
              コメント（含む）
              <input
                value={c.filterComment}
                onChange={(e) => {
                  c.setFilterComment(e.target.value)
                  c.setPage(1)
                }}
                placeholder="部分一致"
                autoComplete="off"
              />
            </label>
          </div>
        </details>
      </div>
      <div ref={listRef} tabIndex={-1} className="events-list" aria-busy={loading ? 'true' : undefined}>
      {failed && (
        <div className="error-banner events-list__error" role="alert">
          <p className="events-list__error-text">
            イベントを取得できませんでした。{c.listError}
            {rows.length > 0 && c.fetchedAt
              ? ` 表示中の一覧は ${formatIsoInTimeZone(c.fetchedAt, c.timeZone)} に取得したものです。`
              : null}
          </p>
          <button
            ref={retryButtonRef}
            type="button"
            className="btn btn--gray"
            aria-disabled={retrying ? 'true' : undefined}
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
      {rows.length === 0 ? (
        loading ? (
          <div className="events-list__skeleton" aria-hidden="true">
            <div className="skeleton events-list__skeleton-row" />
            <div className="skeleton events-list__skeleton-row" />
            <div className="skeleton events-list__skeleton-row" />
          </div>
        ) : failed ? null : status === 'invalid' ? (
          <p className="table-empty">期間を直すと一覧を表示します。</p>
        ) : (
          <p className="table-empty">条件に一致するイベントはありません</p>
        )
      ) : (
      <table className="table">
        <thead>
          <tr>
            <th>時刻</th>
            <th>種別</th>
            <th>ガイド</th>
            <th>重大度</th>
            <th>スコア</th>
            <th>メッセージ</th>
            <th>運用メモ</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => (
            <tr
              key={e.id}
              className={
                shouldHighlightEventRowForAction(e.type_guide) ? 'event-row--action-required' : undefined
              }
            >
              <td>{formatIsoInTimeZone(e.occurred_at, c.timeZone)}</td>
              <td className="event-type-cell">{withDotBreaks(e.event_type)}</td>
              <td className="event-type-guide-cell">
                {e.type_guide ? (
                  <div className="event-type-guide-cell__wrap">
                    <details className="event-type-guide-details">
                      <summary className="event-type-guide-summary">表示</summary>
                      <EventTypeGuideBody guide={e.type_guide} />
                    </details>
                    <div
                      className="event-type-guide-popover"
                      role="tooltip"
                      aria-hidden="true"
                    >
                      <EventTypeGuideBody guide={e.type_guide} />
                    </div>
                  </div>
                ) : (
                  '—'
                )}
              </td>
              <td>
                <SeverityBadge severity={e.severity} />
              </td>
              <td>
                <ScoreBadge score={e.notable_score} />
              </td>
              <td className="msg event-message-cell">
                {e.message}
                <p className="event-correlation-links">
                  <a className="timeline-link" href={logsAroundEvent(e.vcenter_id, e.occurred_at)}>
                    前後5分のログ
                  </a>
                  <TimelineLink
                    at={e.occurred_at}
                    vcenterId={e.vcenter_id}
                    entity={e.entity_name}
                    entityMoid={e.vcenter_id ? e.entity_moid : undefined}
                    ariaLabel={`${e.entity_name || e.event_type}（${formatIsoInTimeZone(e.occurred_at, c.timeZone)}）をタイムラインで見る`}
                  />
                  {canEditComment && (
                    <IncidentLinkButton compact source={{ kind: 'events', items: [{ id: e.id, occurred_at: e.occurred_at }] }} />
                  )}
                </p>
              </td>
              <td className="event-comment-cell">
                {c.editingCommentId === e.id ? (
                  <div className="event-comment-edit">
                    <textarea
                      className="event-comment-textarea"
                      value={c.commentDraft}
                      onChange={(ev) => c.setCommentDraft(ev.target.value)}
                      rows={3}
                      maxLength={8000}
                      aria-label="運用メモ"
                    />
                    <div className="event-comment-actions">
                      <button
                        type="button"
                        className="btn btn--filled"
                        aria-disabled={c.savingComment ? 'true' : undefined}
                        onClick={() => void c.saveComment(e.id)}
                      >
                        {c.savingComment ? '保存中…' : '保存'}
                      </button>
                      <button type="button" className="btn btn--gray" onClick={c.cancelCommentEdit}>
                        キャンセル
                      </button>
                    </div>
                  </div>
                ) : (
                  <div
                    className={
                      e.user_comment?.trim() ? 'event-comment-view event-comment-view--filled' : 'event-comment-view'
                    }
                  >
                    <span className="event-comment-preview">
                      {e.user_comment?.trim() ? e.user_comment : '—'}
                    </span>
                    {canEditComment && (
                      <button
                        type="button"
                        className="btn btn--outline"
                        onClick={() => c.beginCommentEdit(e)}
                      >
                        編集
                      </button>
                    )}
                  </div>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      )}
      </div>
      {c.total > 0 && (
        <Pagination
          position="bottom"
          total={c.total}
          start={c.start}
          end={c.end}
          canPrev={c.canPrev}
          canNext={c.canNext}
          loading={loading}
          totalUnknown={countUnknown}
          onPrev={() => c.setPage((p) => Math.max(1, p - 1))}
          onNext={() => c.setPage((p) => p + 1)}
        />
      )}
    </IncidentLinkDialogProvider>
  )
}
