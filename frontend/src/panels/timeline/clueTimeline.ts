import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

type ClueTimelineSource = {
  first_signal?: { title: string; entity_name?: string | null; timestamp_utc?: string | null; entity_match?: 'primary' | 'related' | null } | null
  detected_patterns?: readonly { title: string; entity_name?: string | null; entity_moid?: string | null; first_utc?: string | null }[]
  config_changes?: readonly { label: string; entity_name?: string | null; entity_moid?: string | null; first_utc?: string | null }[] | null
}

type Clue = {
  kind: 'signal' | 'pattern' | 'change'
  title: string
  target?: string | null
  timeMs: number | null
  /** 最初の兆候が、絞り込んだ対象を関連する対象としてだけ持つイベントか（Issue #572）。 */
  related?: boolean
}

function clue(kind: Clue['kind'], title: string, target: Clue['target'], at?: string | null): Clue {
  const ms = at ? parseApiUtcInstantMs(at) : NaN
  return { kind, title, target, timeMs: Number.isFinite(ms) ? ms : null }
}

/** 開始時刻の昇順。同時刻と時刻不明の項目は、兆候・障害・変更の順と種別内の応答順を保つ。 */
export function chronologicalClues({ first_signal, detected_patterns = [], config_changes }: ClueTimelineSource): Clue[] {
  const clues: Clue[] = []
  if (first_signal) {
    clues.push({
      ...clue('signal', first_signal.title, first_signal.entity_name, first_signal.timestamp_utc),
      ...(first_signal.entity_match === 'related' ? { related: true } : {}),
    })
  }
  for (const pattern of detected_patterns) {
    clues.push(clue('pattern', pattern.title, pattern.entity_name || pattern.entity_moid, pattern.first_utc))
  }
  for (const change of config_changes ?? []) {
    clues.push(clue('change', change.label, change.entity_name || change.entity_moid, change.first_utc))
  }
  const unknownTimeLast = Number.MAX_SAFE_INTEGER
  return clues.sort((a, b) => (a.timeMs ?? unknownTimeLast) - (b.timeMs ?? unknownTimeLast))
}
