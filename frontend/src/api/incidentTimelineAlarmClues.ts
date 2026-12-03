import { apiPost } from '../api'
import {
  incidentTimelineAlarmCluesSchema,
  type IncidentTimelineAlarmCluesRequest,
} from './schemas/incidentTimelineAlarmClues'

export async function postIncidentTimelineAlarmClues(body: IncidentTimelineAlarmCluesRequest, signal: AbortSignal) {
  const response = await apiPost<unknown>('/api/incident-timeline/alarm-clues', body, undefined, signal)
  return incidentTimelineAlarmCluesSchema.parse(response)
}
