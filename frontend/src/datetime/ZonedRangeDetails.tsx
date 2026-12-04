import type { ReactNode } from 'react'
import { ZonedRangeFields, type ZonedRangeParts } from './ZonedRangeFields'

type ZonedRangeDetailsProps = {
  summaryLabel?: string
  /** 折りたたんだときに見出しの横に出す、今の期間の要約。 */
  displayLabel?: string
  hint: ReactNode
  value: ZonedRangeParts
  onChange: (next: ZonedRangeParts) => void
  onQuickPreset?: (durationMs: number) => void
  className?: string
  /** 説明と入力欄のあいだに置くもの（グラフの自動更新など）。 */
  children?: ReactNode
  /** 入力欄の下に置くもの（「適用」ボタンなど）。 */
  footer?: ReactNode
}

/** 折りたためる「表示期間」（グラフ・チャット・タイムラインで共通）。 */
export function ZonedRangeDetails({
  summaryLabel = '表示期間',
  displayLabel,
  hint,
  value,
  onChange,
  onQuickPreset,
  className,
  children,
  footer,
}: ZonedRangeDetailsProps) {
  return (
    <details className={className ? `toolbar__filters-details ${className}` : 'toolbar__filters-details'}>
      <summary className="toolbar__filters-summary">
        <span className="toolbar__filters-summary__title">{summaryLabel}</span>
        {displayLabel !== undefined && <span className="toolbar__filters-summary__preview">{displayLabel}</span>}
      </summary>
      <p className="hint toolbar__filters-hint">{hint}</p>
      {children}
      <ZonedRangeFields value={value} onChange={onChange} onQuickPreset={onQuickPreset} />
      {footer}
    </details>
  )
}
