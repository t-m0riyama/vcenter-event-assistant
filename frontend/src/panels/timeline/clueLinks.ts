import type { IncidentTimelineViewResponse, TimelineDetectedPattern, TimelineDetectedPatternGroup } from '../../api/schemas'
import type { IncidentTimelineAlarmClues } from '../../api/schemas/incidentTimelineAlarmClues'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { clueRows, type HighlightRule, type TimelineClue } from './clueRows'
import { detectedPatternRows, patternGroupScopeLabel } from './clueSummary'
import { itemTitleBesideEntity, itemTitleIncludesEntity } from './timelineLabels'

export type ClueTab = 'detection' | 'comparison'

export type ClueLink = ReturnType<typeof clueRows> & {
  key: string
  tab: ClueTab | null
  name: string
  description: string
  rowDetail: string
  kind: TimelineClue['kind']
  /** 一覧の強調に持たせる当て方（6.5）。条件を変えたあとも、これで表示中の一覧と照らし合わせる。 */
  match: Pick<Extract<HighlightRule, { kind: 'clue' }>, 'clue' | 'alarm'>
}

/**
 * 障害パターンの検知を一意に決める組（Issue #573）。カードには、`detected_patterns` とは別に作られた
 * `detected_pattern_rows` の検知やまとまりのメンバーが渡るので、オブジェクトの同一性ではなくこの組で引く。
 */
export function patternClueId(data: TimelineDetectedPattern): string {
  return JSON.stringify([data.pattern_id, data.vcenter_id, data.entity_moid, data.device_id, data.first_utc, data.last_utc, data.event_ids[0] ?? null])
}

/**
 * まとまりの対象を決める組（Issue #573 の PR D）。パターン・vCenter・対象の種類・対象の値（デバイス ID は小文字にする）。
 * 開閉の状態の鍵（`patternGroupKeys`）と手掛かりの鍵（`patternGroupClueId`）で共有する。
 */
export function patternGroupScope(group: TimelineDetectedPatternGroup): (string | null)[] {
  const { scope } = group
  return [group.pattern_id, group.vcenter_id, scope.kind, (scope.kind === 'device' ? scope.device_id?.toLowerCase() : scope.moid) ?? null]
}

/**
 * まとまりの手掛かりの鍵（Issue #573 の PR D）。対象の組に最初の時刻を添える。
 * 更新であとのメンバーが加わって終わりの時刻が延びても変わらないので、強調から「手掛かりに戻る」で同じカードへ戻れる。
 * 連鎖の上限で同じ対象のまとまりが分かれたときは、最初の時刻で見分ける。
 */
export function patternGroupClueId(group: TimelineDetectedPatternGroup): string {
  return JSON.stringify([...patternGroupScope(group), group.first_utc])
}

export type ClueActions = {
  find: (data: TimelineClue['data']) => ClueLink | undefined
  highlight: (link: ClueLink, includeRelated: boolean) => void
}

function describeClue({ kind, data }: TimelineClue): { identity: unknown[]; name: string; details: (string | null | undefined)[] } {
  switch (kind) {
    case 'signal':
      return {
        identity: [data.id],
        name: '最初の兆候',
        details: [
          ...(itemTitleIncludesEntity(data) ? [data.title] : [itemTitleBesideEntity(data), data.entity_name]),
          data.vcenter_name ?? data.vcenter_id,
        ],
      }
    case 'pattern':
      return {
        identity: [data.pattern_id, data.vcenter_id, data.entity_moid, data.first_utc, data.event_ids[0] ?? data.last_utc],
        name: data.title,
        details: [data.entity_name || data.entity_moid, data.vcenter_name ?? data.vcenter_id, data.device_id,
          data.event_ids[0] === undefined ? null : `イベント ID ${data.event_ids[0]}`],
      }
    case 'patternGroup':
      return {
        identity: [patternGroupClueId(data)],
        name: data.title,
        details: [patternGroupScopeLabel(data), data.vcenter_name ?? data.vcenter_id],
      }
    case 'change':
      return {
        identity: [data.kind, data.vcenter_id ?? null, data.entity_moid ?? null, data.entity_moid ? null : data.entity_name,
          data.first_utc, data.event_ids[0] ?? data.last_utc],
        name: '構成変更',
        details: [data.label, data.entity_name || data.entity_moid, data.vcenter_name ?? data.vcenter_id, data.user_names.join('、')],
      }
    case 'target':
      return {
        identity: [data.vcenter_id ?? null, data.entity_moid ?? null, data.entity_moid ? null : data.entity_name],
        name: '影響の大きい対象',
        details: [data.entity_name, data.vcenter_name ?? data.vcenter_id],
      }
    case 'newEvent':
      return { identity: [data.event_type], name: '初めて出たイベント種別', details: [data.event_type] }
    case 'unusualEvent':
      return {
        identity: [data.vcenter_id, data.event_type, data.hour_start_utc ?? null],
        name: '平常より多いイベント種別',
        details: [data.event_type, data.vcenter_name ?? data.vcenter_id],
      }
    case 'unusualMetric':
      return {
        identity: [data.vcenter_id, data.entity_moid, data.metric_key, data.hour_start_utc ?? null],
        name: '平常から外れた指標',
        details: [data.entity_name || data.entity_moid, data.metric_key, data.vcenter_name ?? data.vcenter_id],
      }
    case 'unusualLog':
      return {
        identity: [data.vcenter_id, data.host, data.hour_start_utc ?? null],
        name: 'エラーログが多いホスト',
        details: [data.host, data.vcenter_name ?? data.vcenter_id],
      }
    case 'newLog':
      return { identity: [], name: '初めて警告以上で出たログの型', details: [] }
  }
}

/** 両タブにあるカードを一覧と照合する。アラーム選択中はその応答を使う。 */
export function buildClueLinks(
  view: IncidentTimelineViewResponse | null,
  { alarmId, alarm, includesEvents, changesWithTarget, logsNotCollected, timeZone, patternEventTypes }: {
    alarmId: string | undefined
    alarm: IncidentTimelineAlarmClues | null
    includesEvents: boolean
    changesWithTarget: boolean
    logsNotCollected: boolean
    timeZone: string
    patternEventTypes: ReadonlyMap<string, ReadonlySet<string>>
  },
) {
  const byKey = new Map<string, ClueLink>()
  const byData = new Map<TimelineClue['data'], ClueLink>()
  const byRow = new Map<string, ClueLink[]>()
  const byPattern = new Map<string, ClueLink>()
  if (!view) return { byKey, byData, byRow, byPattern }

  /** `listRows` が偽なら一覧の行には付けない（まとまりのメンバー。行にはまとまりの手掛かりを付ける）。 */
  const add = (clue: TimelineClue, tab: ClueTab | null, scope: string, listRows = true) => {
    const { identity, name, details } = describeClue(clue)
    const { data } = clue
    const start = 'first_utc' in data ? data.first_utc : 'hour_start_utc' in data ? data.hour_start_utc : null
    const at = start ? formatIsoInTimeZone(start, timeZone) : null
    const description = [...details, at].filter(Boolean).join('・')
    const rowDetail = [clue.kind === 'pattern' ? clue.data.device_id : details[0], at].filter(Boolean).join('・')
    const match = { clue, alarm: scope === `alarm:${alarmId}` ? alarm ?? undefined : undefined }
    const link = {
      key: JSON.stringify([scope, clue.kind, ...identity]), tab, kind: clue.kind, name, description, rowDetail, match,
      ...clueRows(clue, view, {
        alarm: match.alarm,
        patternEventTypes: clue.kind === 'pattern' || clue.kind === 'patternGroup' ? patternEventTypes.get(clue.data.pattern_id) : undefined,
      }),
    }
    byKey.set(link.key, link)
    byData.set(data, link)
    if (clue.kind === 'pattern') byPattern.set(patternClueId(clue.data), link)
    if (!listRows || clue.kind === 'target' || clue.kind === 'newEvent') return
    for (const { id } of link.primary) {
      const links = byRow.get(id)
      if (links) links.push(link)
      else byRow.set(id, [link])
    }
  }
  const { highlights } = view
  const detection = alarmId ? alarm : highlights
  const scope = alarmId ? `alarm:${alarmId}` : 'period'
  if (detection?.first_signal) add({ kind: 'signal', data: detection.first_signal }, 'detection', scope)
  if (!alarmId) {
    // カードと同じく、まとまりを 1 行とした一覧から作る（Issue #573 の PR D）。今の検知の 20 件に入らないメンバーにも付く。
    for (const row of detectedPatternRows(highlights).rows) {
      if (row.kind === 'detection') {
        add({ kind: 'pattern', data: row.detection }, 'detection', scope)
        continue
      }
      add({ kind: 'patternGroup', data: row.group }, 'detection', scope)
      for (const data of row.group.members) add({ kind: 'pattern', data }, 'detection', scope, false)
    }
  }
  if (changesWithTarget) {
    for (const data of highlights.config_changes ?? []) add({ kind: 'change', data }, null, 'target')
  }
  if (alarmId || (includesEvents && !changesWithTarget)) {
    for (const data of detection?.config_changes ?? []) add({ kind: 'change', data }, 'detection', scope)
  }
  if (!alarmId) {
    for (const data of highlights.top_entities) add({ kind: 'target', data }, 'detection', scope)
  }
  for (const data of detection?.new_event_types ?? []) add({ kind: 'newEvent', data }, 'comparison', scope)
  if (!alarmId && highlights.baseline_status === 'ok') {
    for (const data of highlights.unusual_event_types ?? []) add({ kind: 'unusualEvent', data }, 'comparison', scope)
    for (const data of highlights.unusual_metrics ?? []) add({ kind: 'unusualMetric', data }, 'comparison', scope)
    if (!logsNotCollected) {
      for (const data of highlights.unusual_log_hosts ?? []) add({ kind: 'unusualLog', data }, 'comparison', scope)
    }
  }
  return { byKey, byData, byRow, byPattern }
}

/**
 * カードのデータから手掛かりを引く。障害パターンの検知は検知の組で引く（`detected_patterns` と `detected_pattern_rows` の
 * 別のオブジェクトでも同じ検知なら当たる）。まとまりはカードも手掛かりも `detected_pattern_rows` の同じオブジェクトから作るので、
 * オブジェクトで引けば足りる。
 */
export function findClueLink(links: ReturnType<typeof buildClueLinks>, data: TimelineClue['data']): ClueLink | undefined {
  const found = links.byData.get(data)
  if (found || !('pattern_id' in data) || 'members' in data) return found
  return links.byPattern.get(patternClueId(data))
}

export function rowClueLabel(link: ClueLink, clues: readonly ClueLink[]): string {
  const sameName = clues.filter((candidate) => candidate.name === link.name)
  if (sameName.length === 1) return link.name
  if (link.rowDetail && sameName.filter((candidate) => candidate.rowDetail === link.rowDetail).length === 1) {
    return `${link.name}（${link.rowDetail}）`
  }
  if (link.description && sameName.filter((candidate) => candidate.description === link.description).length === 1) {
    return `${link.name}（${link.description}）`
  }
  return `${link.name}（${[link.rowDetail, `候補 ${sameName.indexOf(link) + 1}`].filter(Boolean).join('・')}）`
}

export function clueFocusProps(link: ClueLink | undefined) {
  if (!link) return {}
  return { 'data-clue-key': link.key, tabIndex: -1, 'aria-label': [link.name, link.description].filter(Boolean).join('・') }
}
