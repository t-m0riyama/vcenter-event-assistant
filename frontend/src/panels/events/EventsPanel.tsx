import { useCallback, useContext, useEffect, useMemo, useRef } from 'react'
import './EventsPanel.css'

import { logsAroundEvent } from '../../routing/correlationRange'
import type { EventRow } from '../../api/schemas'
import {
  formatIsoInTimeZone,
} from '../../datetime/formatIsoInTimeZone'
import { ZonedRangeFields } from '../../datetime/ZonedRangeFields'
import { EVENT_PAGE_SIZES } from '../../events/constants'
import { EventEntityCell } from '../../events/EventEntityCell'
import { EventTypeGuideBody } from '../../events/EventTypeGuideBody'
import { vcenterNameLookup } from '../../events/vcenterNameLookup'
import { withDotBreaks } from '../../events/withDotBreaks'
import { shouldHighlightEventRowForAction } from '../../events/eventTypeGuideHighlight'
import { summarizeEventTextFilters } from '../../events/eventFilterSummary'
import { ScoreBadge, SeverityBadge } from '../../components/badges'
import { ListState } from '../../components/ListState'
import { Pagination } from '../../components/Pagination'
import { ExplainInChatButton } from '../../components/ExplainInChatButton'
import { ExplainInChatContext } from '../../components/explainInChatContext'
import { TimelineLink } from '../../components/TimelineLink'
import { UseTimelineConditionButton } from '../../components/UseTimelineConditionButton'
import { useEventsPanelController } from '../../hooks/useEventsPanelController'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { useAutoRefreshPreferences } from '../../preferences/useAutoRefreshPreferences'
import { asArray } from '../../utils/asArray'
import { zonedRangePartsToCombinedInputs } from '../../datetime/zonedRangeParts'
import { IncidentLinkButton, IncidentLinkDialogProvider } from '../incidents/IncidentLinkDialog'
import { useAuth } from '../../auth/useAuth'

/** イベント一覧パネル（フィルタ・ページング・詳細・CSV export）。 */
export function EventsPanel({ onError, active = true }: { onError: (e: string | null) => void; active?: boolean }) {
  const canEditComment = useAuth().hasRole('operator')
  const canExplain = useContext(ExplainInChatContext) !== null
  const c = useEventsPanelController(onError)
  const rangeInputs = zonedRangePartsToCombinedInputs(c.rangeParts)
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
  const { status, reloadIfFailed } = c
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) reloadIfFailed()
    wasActiveRef.current = active
  }, [active, reloadIfFailed])

  const rows = asArray<EventRow>(c.rows)
  const loading = status === 'loading'
  const failed = status === 'error'
  const countUnknown = failed || status === 'invalid'
  // vCenter が 2 台以上で、1 台に絞っていないときだけ、対象の下に vCenter 名を添える（Issue #543）
  const vcenterNameOf = useMemo(() => vcenterNameLookup(c.vcenters), [c.vcenters])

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
        <UseTimelineConditionButton onApply={c.applyTimelineCondition} />
        <details className="toolbar__filters-details">
          <summary className="toolbar__filters-summary">
            <span className="toolbar__filters-summary__title">絞り込み条件</span>
            <span className="toolbar__filters-summary__preview">
              {summarizeEventTextFilters({
                eventType: c.filterEventType,
                entity: c.filterEntity,
                severity: c.filterSeverity,
                message: c.filterMessage,
                comment: c.filterComment,
                rangeFrom: rangeInputs.rangeFromInput,
                rangeTo: rangeInputs.rangeToInput,
              })}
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
          <div className="toolbar__filters" aria-label="イベントの絞り込み（種別・対象・重大度・メッセージ・コメント）">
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
              対象（含む）
              <input
                value={c.filterEntity}
                onChange={(e) => {
                  c.setFilterEntity(e.target.value)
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
                placeholder="例: warning、警告"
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
      {c.filterEntityMoid && c.vcenterId && (
        <p className="events-entity-moid-filter">
          <span>
            対象を moid <code>{c.filterEntityMoid}</code> で絞っています（関連する対象として出たイベントを含みます。期間の終わりの時刻ちょうどのイベントは含みません）。
            {c.filterEntityMoidName && `moid の無い古いイベントは、対象名「${c.filterEntityMoidName}」で拾います（大文字と小文字を区別しない完全一致。タイムラインと同じ）。`}
          </span>
          <button type="button" className="btn btn--gray" onClick={c.clearFilterEntityMoid}>対象の絞り込みを外す</button>
        </p>
      )}
      <ListState
        list={c}
        noun="イベント"
        hasRows={rows.length > 0}
        timeZone={c.timeZone}
        empty="条件に一致するイベントはありません"
        className="events-list"
      >
      {/* 「解説」が出る利用者だけ、メッセージの列にその分の幅を確保する（EventsPanel.css） */}
      <table className={canExplain ? 'table event-table--explain' : 'table'}>
        <thead>
          <tr>
            <th>時刻</th>
            <th>種別</th>
            <th>ガイド</th>
            <th>対象</th>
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
              <td className="event-time-cell">{formatIsoInTimeZone(e.occurred_at, c.timeZone)}</td>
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
              <EventEntityCell
                event={e}
                vcenterName={c.vcenterId ? undefined : vcenterNameOf(e.vcenter_id)}
              />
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
                  {/*
                    「この出来事を説明させる」（Issue #557）。新しい列は足さず、行の操作の並びに置く。
                    行の高さを変えないよう見える文は 2 文字にし、何をするかは読み上げの名前と title で伝える。
                    タイムラインの障害パターンのカードの「説明」（説明文を開く）と取り違えないよう「解説」にする。
                    狭い画面で 1 段に収まりやすいよう、文の長い「インシデントに追加」より前に置く。
                  */}
                  <ExplainInChatButton
                    subject={{ kind: 'イベント', typeName: e.event_type, entityName: e.entity_name, at: e.occurred_at, vcenterId: e.vcenter_id }}
                    timeZone={c.timeZone}
                  >
                    解説
                  </ExplainInChatButton>
                  {canEditComment && (
                    <IncidentLinkButton compact source={{ kind: 'events', items: [{ id: e.id, occurred_at: e.occurred_at }] }} />
                  )}
                </p>
              </td>
              <td
                className={
                  c.editingCommentId === e.id ? 'event-comment-cell event-comment-cell--editing' : 'event-comment-cell'
                }
              >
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
      </ListState>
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
