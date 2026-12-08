import type { VCenter } from '../../api/schemas'
import { UseTimelineConditionButton } from '../../components/UseTimelineConditionButton'
import type { SharedTimelineCondition, TimelineCopyResult } from '../../hooks/timelineConditionShare'
import { groupMetricKeys, metricOptionLabel } from '../../metrics/metricLabels'
import type { MetricTargetChoice, MetricTargetOption } from '../../metrics/metricTarget'

type MetricsToolbarProps = {
  vcenters: VCenter[]
  vcenterId: string
  setVcenterId: (value: string) => void
  /** 対象の欄（Issue #548）。VM・ホストの指標で、vCenter を選んでいるときだけ選べる。 */
  targetChoice: MetricTargetChoice
  selectedTarget: MetricTargetOption | null
  /** 空文字は「すべて」（絞り込みを外す）。 */
  onSelectTarget: (moid: string) => void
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
  targetChoice,
  selectedTarget,
  onSelectTarget,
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
        対象
        {/*
          選べないときは理由を選択肢の文で示す（欄の幅と高さを変えない）。理由が読み上げられるよう、disabled にはせず
          （Tab の順から外れる）aria-disabled にする。選択肢は値の空の理由 1 つだけなので、選んでも何も起きない。
          候補は同じ名前を moid で見分ける。点が表示の上限で切れていれば、末尾に選べない一言を添える。
        */}
        <select
          className="toolbar__target-select"
          value={targetChoice.status === 'ready' ? (selectedTarget?.moid ?? '') : ''}
          aria-disabled={targetChoice.status !== 'ready' ? true : undefined}
          onChange={(e) => {
            if (targetChoice.status === 'ready') onSelectTarget(e.target.value)
          }}
        >
          {targetChoice.status === 'needs-vcenter' ? (
            <option value="">vCenter を選ぶと選べます</option>
          ) : targetChoice.status === 'unsupported-metric' ? (
            <option value="">この指標では選べません</option>
          ) : (
            <>
              <option value="">すべて</option>
              {targetChoice.options.map((o) => (
                <option key={o.moid} value={o.moid}>
                  {o.name}（{o.moid}）
                </option>
              ))}
              {targetChoice.partial && <option value="" disabled>候補は一部です（期間を短くすると増えます）</option>}
            </>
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
      {metricTotal !== null && !loading && (
        <span className="metric-total">
          条件一致: {metricTotal} 件（表示: {pointsCount} 件まで）
        </span>
      )}
    </div>
  )
}
