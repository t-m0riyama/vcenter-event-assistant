import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { patternGroupScopeLabel } from './clueSummary'
import { itemTitleIncludesEntity, titleStartsWithEntity, type LabeledItem } from './timelineLabels'

type PatternSource = { title: string; entity_name?: string | null; entity_moid?: string | null; first_utc?: string | null }

type ClueTimelineSource = {
  first_signal?: LabeledItem & { timestamp_utc?: string | null; entity_match?: 'primary' | 'related' | 'member' | null } | null
  detected_patterns?: readonly PatternSource[]
  /** まとまりを 1 行とした一覧（Issue #573）。あればこちらで並べる。null・省略は古い結果。 */
  detected_pattern_rows?: readonly (
    | { kind: 'detection'; detection: PatternSource }
    | { kind: 'group'; group: Parameters<typeof patternGroupScopeLabel>[0] & { title: string; first_utc?: string | null } }
  )[] | null
  config_changes?: readonly { label: string; entity_name?: string | null; entity_moid?: string | null; first_utc?: string | null }[] | null
}

type Clue = {
  kind: 'signal' | 'pattern' | 'change'
  title: string
  /** 題に添える対象。題に既に入っているときは null（重ねて出さない）。 */
  target?: string | null
  timeMs: number | null
  /** 最初の兆候が、絞り込んだ対象を関連する対象としてだけ持つイベントか（Issue #572）。 */
  related?: boolean
}

function clue(kind: Clue['kind'], title: string, target: Clue['target'], at?: string | null): Clue {
  const ms = at ? parseApiUtcInstantMs(at) : NaN
  return { kind, title, target: titleStartsWithEntity(title, target) ? null : target, timeMs: Number.isFinite(ms) ? ms : null }
}

/** 開始時刻の昇順。同時刻と時刻不明の項目は、兆候・障害・変更の順と種別内の応答順を保つ。 */
export function chronologicalClues({ first_signal, detected_patterns = [], detected_pattern_rows, config_changes }: ClueTimelineSource): Clue[] {
  const clues: Clue[] = []
  if (first_signal) {
    clues.push({
      ...clue('signal', first_signal.title, null, first_signal.timestamp_utc),
      // ログの行は、前方一致ではなくホストの表記と比べる（Issue #569）。
      target: itemTitleIncludesEntity(first_signal) ? null : first_signal.entity_name,
      ...(first_signal.entity_match === 'related' ? { related: true } : {}),
    })
  }
  const rows = detected_pattern_rows ?? detected_patterns.map((detection) => ({ kind: 'detection' as const, detection }))
  for (const row of rows) {
    if (row.kind === 'group') {
      clues.push(clue('pattern', row.group.title, patternGroupScopeLabel(row.group), row.group.first_utc))
    } else {
      const pattern = row.detection
      clues.push(clue('pattern', pattern.title, pattern.entity_name || pattern.entity_moid, pattern.first_utc))
    }
  }
  for (const change of config_changes ?? []) {
    clues.push(clue('change', change.label, change.entity_name || change.entity_moid, change.first_utc))
  }
  const unknownTimeLast = Number.MAX_SAFE_INTEGER
  return clues.sort((a, b) => (a.timeMs ?? unknownTimeLast) - (b.timeMs ?? unknownTimeLast))
}
