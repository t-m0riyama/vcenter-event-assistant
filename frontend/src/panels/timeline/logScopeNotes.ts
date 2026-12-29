import type { IncidentTimelineViewResponse } from '../../api/schemas'

/**
 * ログを集計していない理由（Issue #569）。
 *
 * - `noName`: 対象名が無く、対象の moid に結んだ、使えるホストの対応も無い。
 * - `linkCheck`: 対象名はあるが、同じ表記の対応が別のホストのものか、使えない状態。応答からは、どちらかは分からない。
 * - `nameMissing`: `log_scope` の無い古い応答・保存結果で、対象名が無い。対応を見たかが分からないので、理由は対象名だけを書く。
 */
export type LogsNotCollectedReason = 'noName' | 'linkCheck' | 'nameMissing'

type Place = 'overview' | 'status' | 'clues' | 'alarmClues' | 'symptom'

const SHORT: Record<LogsNotCollectedReason, string> = {
  noName: 'ログは対象名と使える対応が無く集計していません',
  linkCheck: 'ログはホストの対応を使えないため集計していません',
  nameMissing: 'ログは対象名が無いため集計していません',
}

const CLUES: Record<LogsNotCollectedReason, string> = {
  noName: 'ログは取得していません（対象名も、使えるログのホストの対応も無いため）。',
  linkCheck: 'ログは取得していません（対象名と同じ表記のログのホストの対応が、別のホストのものか、使えない状態のため）。',
  nameMissing: 'ログは取得していません（対象名がないため）。',
}

/** 直し方まで書くのは、件数の推移の見出しの下と、対象がタイムラインと違うことのあるアラームの手掛かりだけ。 */
const NOTES: Record<Place, Record<LogsNotCollectedReason, string>> = {
  overview: {
    noName: '対象名も、使えるログのホストの対応も無いため、エラーログは集計していません。'
      + 'ESXi ホストなら、調査条件で対象名を指定するか、管理者がログのホストの対応を付けてください。',
    linkCheck: '対象名と同じ表記のログには、別のホストへの対応か、使えない状態の対応が付いているため、エラーログは集計していません。'
      + '管理者がログのホストの対応を確かめ直してください。',
    nameMissing: '対象名が無いため、エラーログは集計していません。',
  },
  status: SHORT,
  symptom: SHORT,
  clues: CLUES,
  alarmClues: {
    noName: `${CLUES.noName}ESXi ホストのアラームなら、管理者がログのホストの対応を付けると取得します。`,
    linkCheck: `${CLUES.linkCheck}管理者が対応を確かめ直してください。`,
    nameMissing: CLUES.nameMissing,
  },
}

/**
 * ログを集計していなければ、その理由を返す。応答の `log_scope` で決める。
 *
 * `guessed` は、`log_scope` の無い応答での推測（対象名が無いので集計していないとみなすか）。
 */
export function logsNotCollectedReason({ scope, entity, guessed }: {
  scope: IncidentTimelineViewResponse['log_scope']
  entity: string | null | undefined
  guessed: boolean
}): LogsNotCollectedReason | null {
  if (scope == null) return guessed ? 'nameMissing' : null
  if (scope !== 'none') return null
  return entity?.trim() ? 'linkCheck' : 'noName'
}

export function logScopeNote(reason: LogsNotCollectedReason, place: Place): string
export function logScopeNote(reason: LogsNotCollectedReason | null, place: Place): string | null
export function logScopeNote(reason: LogsNotCollectedReason | null, place: Place): string | null {
  return reason && NOTES[place][reason]
}
