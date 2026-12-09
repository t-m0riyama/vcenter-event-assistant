import { apiGet } from '../api'
import { searchResponseSchema, type SearchResponse } from './schemas'

/** 検索語の最短の文字数（前後の空白を除く。サーバーの `QUERY_MIN_LENGTH` と同じ）。 */
export const SEARCH_QUERY_MIN_LENGTH = 2
/** 検索語の最長の文字数（サーバーの `QUERY_MAX_LENGTH` と同じ）。 */
export const SEARCH_QUERY_MAX_LENGTH = 100
/** 種類ごとの候補の上限。 */
export const SEARCH_GROUP_LIMIT = 8

/** 対象・イベント種別・インシデントの横断検索。 */
export async function searchAll(query: string, signal?: AbortSignal): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query, limit: String(SEARCH_GROUP_LIMIT) })
  const raw = await apiGet<unknown>(`/api/search?${params}`, signal)
  return searchResponseSchema.parse(raw)
}
