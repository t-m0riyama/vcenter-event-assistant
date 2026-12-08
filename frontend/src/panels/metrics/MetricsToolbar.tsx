import type { VCenter } from '../../api/schemas'
import { UseTimelineConditionButton } from '../../components/UseTimelineConditionButton'
import type { SharedTimelineCondition, TimelineCopyResult } from '../../hooks/timelineConditionShare'
import { groupMetricKeys, metricOptionLabel } from '../../metrics/metricLabels'

type MetricsToolbarProps = {
  vcenters: VCenter[]
  vcenterId: string
  setVcenterId: (value: string) => void
  entityFilter: { moid: string; name: string } | null
  onClearEntityFilter: () => void
  metricKeys: string[]
  metricKey: string
  setMetricKey: (value: string) => void
  chartEventType: string
  setChartEventType: (value: string) => void
  eventTypeOptions: string[]
  loading: boolean
  exportDisabled: boolean
  metricTotal: number | null
  pointsCount: number
  onReload: () => void
  onDownloadSvg: () => void
  onDownloadCsv: () => void
  /** 「タイムラインの条件を使う」（Issue #549）。写した項目を返す。 */
  onUseTimelineCondition: (condition: SharedTimelineCondition) => TimelineCopyResult
}

/** メトリクスパネルのツールバー（vCenter・系列・export 等）。 */
export function MetricsToolbar({
  vcenters,
  vcenterId,
  setVcenterId,
  entityFilter,
  onClearEntityFilter,
  metricKeys,
  metricKey,
  setMetricKey,
  chartEventType,
  setChartEventType,
  eventTypeOptions,
  loading,
  exportDisabled,
  metricTotal,
  pointsCount,
  onReload,
  onDownloadSvg,
  onDownloadCsv,
  onUseTimelineCondition,
}: MetricsToolbarProps) {
  return (
    <div className="toolbar">
      <label>
        vCenter
        <select value={vcenterId} onChange={(e) => setVcenterId(e.target.value)}>
          <option value="">すべて</option>
          {vcenters.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        メトリクスキー
        <select
          className="toolbar__metric-select"
          value={metricKey}
          disabled={metricKeys.length === 0}
          onChange={(e) => setMetricKey(e.target.value)}
        >
          {metricKeys.length === 0 ? (
            <option value="">メトリクスキーがありません</option>
          ) : (
            groupMetricKeys(metricKeys).map((group) => (
              <optgroup key={group.label} label={group.label}>
                {group.keys.map((k) => (
                  <option key={k} value={k}>
                    {metricOptionLabel(k)}
                  </option>
                ))}
              </optgroup>
            ))
          )}
        </select>
      </label>
      <label>
        イベント種別（任意・完全一致）
        <input
          type="text"
          value={chartEventType}
          onChange={(e) => setChartEventType(e.target.value)}
          list="metrics-event-type-options"
          placeholder="例: VmPoweredOnEvent"
          autoComplete="off"
        />
        <datalist id="metrics-event-type-options">
          {eventTypeOptions.map((t) => (
            <option key={t} value={t} />
          ))}
        </datalist>
      </label>
      <button
        type="button"
        className="btn btn--filled"
        disabled={loading || !metricKey}
        onClick={onReload}
      >
        {loading ? '読み込み中…' : '再読み込み'}
      </button>
      <button
        type="button"
        className="btn btn--gray"
        disabled={exportDisabled}
        onClick={onDownloadSvg}
      >
        グラフをダウンロード
      </button>
      <button
        type="button"
        className="btn btn--gray"
        disabled={exportDisabled}
        onClick={onDownloadCsv}
      >
        CSV をダウンロード
      </button>
      <UseTimelineConditionButton onApply={onUseTimelineCondition} placement="beside" />
      {entityFilter && (
        <>
          <span>対象 {entityFilter.name}（{entityFilter.moid}）</span>
          <button type="button" className="btn btn--gray" onClick={onClearEntityFilter}>絞り込みを解除</button>
        </>
      )}
      {metricTotal !== null && !loading && (
        <span className="metric-total">
          条件一致: {metricTotal} 件（表示: {pointsCount} 件まで）
        </span>
      )}
    </div>
  )
}
