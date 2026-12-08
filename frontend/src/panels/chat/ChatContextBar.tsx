import { MetricConditionsToolbar } from '../../components/MetricConditionsToolbar'
import type { MetricConditionsToolbarProps } from '../../components/MetricConditionsToolbar'
import { UseTimelineConditionButton } from '../../components/UseTimelineConditionButton'
import { ZonedRangeDetails } from '../../datetime/ZonedRangeDetails'
import type { SharedTimelineCondition, TimelineCopyResult } from '../../hooks/timelineConditionShare'
import type { ZonedRangeParts } from '../../datetime/ZonedRangeFields'

/** 共通の条件（vCenter・閾値・期間メトリクス）に、表示期間を足したもの。 */
type ChatContextBarProps = Omit<MetricConditionsToolbarProps, 'ariaLabel' | 'metricsCaption' | 'hint' | 'children'> & {
  rangeParts: ZonedRangeParts
  setRangeParts: (next: ZonedRangeParts) => void
  applyRollingPreset: (durationMs: number) => void
  rangeDisplayLabel: string
  /** 「タイムラインの条件を使う」（Issue #549）。写した項目を返す。 */
  onUseTimelineCondition: (condition: SharedTimelineCondition) => TimelineCopyResult
}

/** チャットの集計期間・vCenter・期間メトリクス閾値の入力バー。 */
export function ChatContextBar(props: ChatContextBarProps) {
  const { rangeParts, setRangeParts, applyRollingPreset, rangeDisplayLabel, onUseTimelineCondition } = props
  return (
    <>
      <section className="chat-panel__section">
        <MetricConditionsToolbar
          {...props}
          ariaLabel="チャットの条件"
          metricsCaption="LLM に含めるメトリクス"
          hint="しきい値（%）は CPU とメモリのインシデントの判定に使います。含めるメトリクスは、期間内をバケット平均で LLM に送ります（DB への問い合わせが増えます）。"
        />
      </section>

      {/*
        タイムラインと同じく、表示期間は条件の下に置く。「タイムラインの条件を使う」は期間の右に置く
        （上の欄は 1366 幅で 1 行目が埋まっていて、足すと欄が 1 行伸びるため）。
      */}
      <section className="chat-panel__section chat-panel__range-row">
        <ZonedRangeDetails
          displayLabel={rangeDisplayLabel}
          hint="表示期間は「設定 → 一般」のタイムゾーン上の壁時計です。開始・終了の両方を指定してください。日付のみの場合は開始は 0:00・終了は 23:59 です。クイックで直近の範囲を入れられます。"
          value={rangeParts}
          onChange={setRangeParts}
          onQuickPreset={applyRollingPreset}
        />
        <UseTimelineConditionButton onApply={onUseTimelineCondition} placement="beside" />
      </section>
    </>
  )
}
