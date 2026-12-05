import type { IncidentTimelineManualSnapshotListItem } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { ButtonWithDisabledReason } from '../../components/ButtonWithDisabledReason'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { useTimelineSnapshots } from '../../hooks/useTimelineSnapshots'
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
}

/** 画面下部の折りたたみ（既定は閉じる）。手動スナップショットの保存・一覧・グラフで開く。 */
export function TimelineSnapshotSection({ snapshots: s, exportActivity, canSaveNow, showingSaved = false, shownSnapshotId = null, timeZone, onOpenSnapshotInMetrics, onRecorded }: Props) {
  // 手動スナップショットの保存は operator 以上（閲覧は viewer でもできる）
  const canSave = useAuth().hasRole('operator')
  return (
    <section className="timeline-records__frame timeline-snapshots" aria-label="スナップショット">
      <h3 className="timeline-section-title">
        <button
          type="button"
          className="timeline-snapshots__toggle"
          aria-expanded={s.open}
          aria-controls="timeline-snapshots-body"
          onClick={() => s.setOpen(!s.open)}
        >
          <span aria-hidden="true">{s.open ? '▾' : '▸'}</span> スナップショット
        </button>
      </h3>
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
            <ul className="timeline-snapshots__list">
              {s.items.map((item) => {
                const savedAt = formatIsoInTimeZone(item.created_at ?? item.timestamp_utc, timeZone)
                const label = item.operator_note.trim() || `スナップショット（${savedAt}）`
                const note = Array.from(item.operator_note.trim().replace(/\s+/g, ' '))
                const shortNote = note.length > 40 ? `${note.slice(0, 40).join('')}…` : note.join('')
                return (
                  <li key={item.snapshot_id}>
                    <button
                      type="button"
                      className="btn btn--gray"
                      aria-pressed={s.selectedId === item.snapshot_id}
                      onClick={() => void s.select(item)}
                    >
                      {item.operator_note}
                    </button>{' '}
                    {item.has_result ? <span className="timeline-snapshots__badge">結果あり</span> : null}{' '}
                    {onOpenSnapshotInMetrics ? (
                      <button type="button" className="btn btn--gray" onClick={() => onOpenSnapshotInMetrics(item)}>
                        グラフ
                      </button>
                    ) : null}{' '}
                    {item.has_result && (
                      <TimelineIncidentButton source={{ kind: 'snapshots', ids: [item.snapshot_id], label }} />
                    )}{' '}
                    <span className="timeline-snapshots__time">({savedAt})</span>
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
