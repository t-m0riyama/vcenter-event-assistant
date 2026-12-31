/** 構成の差分を記録する種類。区分（`EntityKind`）でなく種類の名前で決める。同じネットワークでも、記録するのは分散ポートグループだけである。 */
const RECORDED_TYPES: ReadonlySet<string> = new Set([
  'HostSystem', 'VirtualMachine', 'ClusterComputeResource',
  'DistributedVirtualPortgroup', 'VmwareDistributedVirtualSwitch', 'DistributedVirtualSwitch',
])

const UNRECORDED_LABELS: ReadonlyMap<string, string> = new Map([
  ['Datastore', 'データストア'], ['Network', '標準のネットワーク'], ['OpaqueNetwork', 'NSX のネットワーク'],
])

/** 構成の差分を記録していない種類なら、そのことを書く文。記録する種類と、種類が分からない対象（null）では null。 */
export function unrecordedTypeNote(entityType: string | null): string | null {
  if (entityType === null || RECORDED_TYPES.has(entityType)) return null
  const label = UNRECORDED_LABELS.get(entityType)
  return `この種類${label ? `（${label}）` : ''}の構成の差分は記録していません。`
}

/**
 * 差分の API が種類を知らない対象の文。見出しの API はイベントから種類を補うので（作成した直後の VM など）、
 * 「種類が分からない」とは書かない。
 */
export const UNKNOWN_TYPE_NOTE = 'この対象は構成の記録に見つからないため、構成の差分を記録しているかを言えません。'
/** 分散スイッチの値の読み方の注記（Issue #567）。実機で確かめたら外す（計画書の PR F）。 */
export const DVS_UNVERIFIED_NOTE = '分散スイッチの構成の読み方は、実機で確かめていません。vSphere Client の表示と見比べてください。'
/** 記録の始まりが空なのに差分があるとき（vCenter を作り直した後、まだ読めていない間など）。 */
export const DVS_DIFFS_RESTARTED_NOTE = '下の差分は、記録をやり直す前の値です。同じ moid が別の対象を指すことがあります。'
