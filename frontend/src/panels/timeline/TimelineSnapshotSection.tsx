import type { IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { ButtonWithDisabledReason } from '../../components/ButtonWithDisabledReason'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { useTimelineSnapshots } from '../../hooks/useTimelineSnapshots'
import { useRef, useState } from 'react'
import { TimelineEvidenceView, type SnapshotOpen } from './TimelineEvidenceView'
import { TimelineExportControls, type TimelineExportActivity } from './TimelineExportControls'
import { TimelineIncidentButton } from './TimelineIncidentButtons'
import { TIMELINE_VIEWER_REASON } from './timelineEvidence'

type Props = {
  snapshots: ReturnType<typeof useTimelineSnapshots>
  exportActivity: TimelineExportActivity
  /** 表示中の結果があり、保存できる状態か。 */
  canSaveNow: boolean
  /** 保存済みの結果を表示中か（このあいだは新しく保存できない）。 */
  showingSaved?: boolean
  timeZone: string
  onOpenSnapshotInMetrics?: (item: IncidentTimelineManualSnapshotListItem) => void
  /** 表示中の保存結果のスナップショット ID（表示していなければ null）。 */
  shownSnapshotId?: string | null
  /** スナップショットを保存できたときと、表示中の保存結果の調査資料を出力できたとき。 */
  onRecorded?: () => void
  /** 今の開く頼み（一覧の行・インシデント・通知履歴から。開くたびに n が進む）。まだ開いていなければ null。 */
  opened: SnapshotOpen | null
  /** 一覧の行を押したときの開く頼み。どの経路も TimelinePanel の同じ入口を通る。 */
  onOpen: (item: IncidentTimelineManualSnapshotListItem) => void
  /** 通知履歴から開いた材料の区画の「通知履歴に戻る」。 */
  onBackToAlertHistory?: (alertId: number) => void
}

type Item = IncidentTimelineManualSnapshotListItem

/**
 * 発火時の材料の印（Issue #577）。材料の行の無い（手動の）スナップショットは null。状態で決める（``evidence_saved`` は
 * 材料の行が残っているかだけで、どの節も集めていない行でも true なので「材料あり」とは言わない）。
 */
function evidenceBadge({ capture_status: status, evidence_saved: saved }: Item): string | null {
  if (!status) return null
  if (status === 'pending' || status === 'partial') return '集めています'
  if (status === 'skipped') return '集めていません'
  if (status === 'failed') return '集めきれませんでした'
  return saved ? '収集は終わりました' : '材料は残っていません'
}

/** 印の色。終わって材料の残る収集は中立、まだ・集めなかった・集めきれなかった・消えたは注意。 */
function evidenceBadgeTone({ capture_status: status, evidence_saved: saved }: Item): string {
  return status === 'complete' && saved ? 'timeline-snapshots__badge--neutral' : 'timeline-snapshots__badge--warning'
}

/**
 * インシデントに紐付けられるか。サーバが紐付けと同じ条件で返す ``linkable`` を使う。返さない古いサーバでは、
 * 結果のある行だけ（今までの条件）。
 */
function linkable(item: Item): boolean {
  return item.linkable ?? item.has_result
}

/** 画面下部の折りたたみ（既定は閉じる）。手動スナップショットの保存・一覧・グラフで開く。 */
export function TimelineSnapshotSection({ snapshots: s, exportActivity, canSaveNow, showingSaved = false, shownSnapshotId = null, timeZone, onOpenSnapshotInMetrics, onRecorded, opened, onOpen, onBackToAlertHistory }: Props) {
  // 手動スナップショットの保存は operator 以上（閲覧は viewer でもできる）
  const canSave = useAuth().hasRole('operator')
  // 閉じた区画は、同じ開く頼みのあいだ出さない（一覧の行・インシデントのどこから開き直しても、また出す）
  const [closedOpen, setClosedOpen] = useState<number | null>(null)
  const closed = opened !== null && closedOpen === opened.n
  const toggle = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  // 通知履歴から開いたときは、詳細を読めず選択が元へ戻っても、頼まれたスナップショットの区画（と戻る操作）を残す
  const alertId = opened?.alertId
  const shownId = opened && alertId !== undefined ? opened.id : s.selectedId
  const selected = s.items.find((item) => item.snapshot_id === shownId)
  const closeEvidence = () => {
    if (opened) setClosedOpen(opened.n)
    if (alertId !== undefined) {
      onBackToAlertHistory?.(alertId)
      return
    }
    // 開いた行へ戻す。一覧を畳んでいる・行が無いときは、スナップショットの見出し
    const row = list.current?.querySelector<HTMLElement>(`[data-snapshot-id="${CSS.escape(s.selectedId ?? '')}"]`)
    ;(row ?? toggle.current)?.focus()
  }
  return (
    <section className="timeline-records__frame timeline-snapshots" aria-label="スナップショット">
      <h3 className="timeline-section-title">
        <button
          type="button"
          className="timeline-snapshots__toggle"
          ref={toggle}
          aria-expanded={s.open}
          aria-controls="timeline-snapshots-body"
          onClick={() => s.setOpen(!s.open)}
        >
          <span aria-hidden="true">{s.open ? '▾' : '▸'}</span> スナップショット
        </button>
      </h3>
      {/* 一覧を畳んでも（ほかのタブから開いても）見えるよう、折りたたみの外に置く */}
      <TimelineEvidenceView
        snapshotId={closed ? null : shownId}
        item={selected}
        label={selected ? snapshotLabel(selected, timeZone) : undefined}
        timeZone={timeZone}
        onClose={{ label: alertId === undefined ? '閉じる' : '通知履歴に戻る', run: closeEvidence }}
        fromAlertHistory={alertId !== undefined}
        // 開き直すたびに材料を読み直す（区画を閉じずに同じ行を押し直したときも）
        opened={opened?.id === shownId ? opened.n : undefined}
      />
      {s.open ? (
        <div id="timeline-snapshots-body">
          <div className="timeline-snapshots__save">
            {canSave && (
              <label className="timeline-snapshots__note">
                運用メモ（必須）
                <input
                  type="text"
                  value={s.operatorNote}
                  onChange={(e) => s.setOperatorNote(e.target.value)}
                  disabled={s.saving}
                />
              </label>
            )}
            <ButtonWithDisabledReason
              type="button"
              className="btn btn--gray"
              reason={canSave ? undefined : TIMELINE_VIEWER_REASON}
              onClick={() => void s.save().then((saved) => {
                if (saved) onRecorded?.()
              })}
              disabled={s.saving || !canSaveNow || (canSave && s.operatorNote.trim() === '')}
            >
              スナップショットを保存
            </ButtonWithDisabledReason>
            {canSave && (
              <p className="hint">
                {showingSaved
                  ? '保存済みの結果を表示中は保存できません。「現在のデータで再集計」を押すと保存できます。'
                  : '表示中の条件と、保存時点の結果（サーバが集計し直したもの）を保存します。'}
              </p>
            )}
          </div>
          {s.items.length === 0 ? (
            <p className="hint">{s.listFailed
                ? 'スナップショットの一覧を読み込めませんでした。'
                : s.listLoaded
                  ? '保存済みスナップショットはまだありません。'
                  : '読み込み中…'}</p>
          ) : (
            <ul className="timeline-snapshots__list" ref={list}>
              {s.items.map((item) => {
                const savedAt = formatIsoInTimeZone(item.created_at ?? item.timestamp_utc, timeZone)
                const label = snapshotLabel(item, timeZone)
                const note = Array.from(item.operator_note.trim().replace(/\s+/g, ' '))
                const shortNote = note.length > 40 ? `${note.slice(0, 40).join('')}…` : note.join('')
                const badge = evidenceBadge(item)
                return (
                  <li key={item.snapshot_id}>
                    <button
                      type="button"
                      className="btn btn--gray"
                      aria-pressed={s.selectedId === item.snapshot_id}
                      data-snapshot-id={item.snapshot_id}
                      onClick={() => onOpen(item)}
                    >
                      {item.operator_note}
                    </button>{' '}
                    {item.has_result ? <span className="timeline-snapshots__badge">結果あり</span> : null}{' '}
                    {badge && <span className={`timeline-snapshots__badge ${evidenceBadgeTone(item)}`}>{badge}</span>}{' '}
                    {onOpenSnapshotInMetrics ? (
                      <button type="button" className="btn btn--gray" onClick={() => onOpenSnapshotInMetrics(item)}>
                        グラフ
                      </button>
                    ) : null}{' '}
                    {linkable(item) && (
                      <TimelineIncidentButton source={{ kind: 'snapshots', ids: [item.snapshot_id], label }} />
                    )}{' '}
                    <span className="timeline-snapshots__time">({savedAt})</span>
                    {item.capture_status === 'skipped' && item.capture_error && (
                      <span className="hint timeline-snapshots__reason">{item.capture_error}</span>
                    )}
                    <TimelineExportControls
                      activity={exportActivity}
                      source={item.has_result ? { snapshotId: item.snapshot_id } : null}
                      sourceLabel={`スナップショット「${shortNote}」（${savedAt}）`}
                      timeZone={timeZone}
                      unavailableReason={item.has_result ? undefined : '結果が保存されていません。'}
                      // 一覧のほかのスナップショットの出力は、今の調査の記録ではない。
                      onExported={item.snapshot_id === shownSnapshotId ? onRecorded : undefined}
                    />
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      ) : null}
    </section>
  )
}

/** スナップショットの呼び名（運用メモ、無ければ保存した時刻）。 */
function snapshotLabel(item: Item, timeZone: string): string {
  return item.operator_note.trim() || `スナップショット（${formatIsoInTimeZone(item.created_at ?? item.timestamp_utc, timeZone)}）`
}
