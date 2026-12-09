import type { ComponentProps } from 'react'
import type { TimelineConfigChange, TimelineDetectedPattern, TimelineDetectedPatternGroup, TimelineViewItem } from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { IncidentLinkButton } from '../incidents/IncidentLinkDialog'

import { timelineCardLinkSource, timelineGroupLinkSource, timelineRowLinkSource, TIMELINE_VIEWER_REASON } from './timelineEvidence'

export function TimelineIncidentButton({ disabledReasonId, ...props }: ComponentProps<typeof IncidentLinkButton>) {
  const canLink = useAuth().hasRole('operator')
  return (
    <IncidentLinkButton
      {...props}
      disabledReason={canLink || disabledReasonId ? undefined : TIMELINE_VIEWER_REASON}
      disabledReasonId={canLink ? undefined : disabledReasonId}
    />
  )
}

export function TimelineRowIncidentButton({ item }: { item: TimelineViewItem }) {
  const link = timelineRowLinkSource(item)
  return link && <TimelineIncidentButton {...link} />
}

export function TimelineCardIncidentButton({ card, describedBy, selectionSummary }: {
  card: TimelineConfigChange | TimelineDetectedPattern
  describedBy?: string
  selectionSummary?: string
}) {
  const link = timelineCardLinkSource(card)
  if (!link) return null
  return (
    <TimelineIncidentButton
      {...link}
      describedBy={describedBy}
      selectionSummary={selectionSummary}
    />
  )
}

/** まとまりのカードの追加（Issue #573 の PR D）。ホストごとに先頭のイベントを 1 件ずつ、先頭の 20 台分まで。 */
export function TimelineGroupIncidentButton({ group, describedBy, selectionSummary }: {
  group: TimelineDetectedPatternGroup
  describedBy?: string
  selectionSummary?: string
}) {
  const link = timelineGroupLinkSource(group)
  if (!link) return null
  return <TimelineIncidentButton {...link} describedBy={describedBy} selectionSummary={selectionSummary} />
}
