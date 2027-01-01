import { apiDelete, apiGet, apiPut } from '../api'
import { logHostListSchema, type LogHostLink } from './schemas/logHosts'

const base = '/api/log-hosts'

export async function fetchLogHosts(signal?: AbortSignal) {
  return logHostListSchema.parse(await apiGet<unknown>(base, signal))
}

/** 対応を付ける。`link`（今の対応）があれば付け替える。結果は一覧を取り直して見る。 */
export async function saveLogHostLink(
  target: { vcenter_id: string; host: string; host_moid: string }, link: LogHostLink | null,
) {
  await apiPut<unknown>(`${base}/links`, { ...target, ...(link && { revision: link.revision }) })
}

export function deleteLogHostLink(link: LogHostLink) {
  return apiDelete(`${base}/links/${encodeURIComponent(link.id)}?${new URLSearchParams({ revision: link.revision })}`)
}
