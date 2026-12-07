import { apiQuery } from '../api'
import {
  incidentTimelineAlarmCluesSchema,
  type IncidentTimelineAlarmCluesRequest,
} from './schemas/incidentTimelineAlarmClues'

export async function postIncidentTimelineAlarmClues(body: IncidentTimelineAlarmCluesRequest, signal: AbortSignal) {
  const response = await apiQuery<unknown>('/api/incident-timeline/alarm-clues', body, { signal })
  return incidentTimelineAlarmCluesSchema.parse(response)
}
