import type { StoragePathChange } from '../../api/schemas'

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function text(value: unknown): string {
  if (Array.isArray(value)) return value.length > 0 ? value.map(String).join(',') : '（なし）'
  return value === null || value === undefined || value === '' ? '（なし）' : String(value)
}

/** LUN（デバイス ID）の書き方。ホストで区別するデバイスはそれと分かるように添える。 */
export function lunLabel(deviceId: string, hostScoped: boolean): string {
  return hostScoped ? `${deviceId}（このホストで区別するデバイス）` : deviceId
}

/** パスの書き方。名前は vmhbaN:CN:TN:LN の形のときだけ API が返す。ほかはアダプターで書く。 */
function pathLabel(change: StoragePathChange): string {
  const name = change.path_name ?? (change.adapter ? `アダプター ${change.adapter} のパス` : '名前を出さないパス')
  if (!change.device_id) return name
  return `${name}（LUN ${change.device_id}${change.host_scoped ? '・このホストで区別するデバイス' : ''}）`
}

/** 名前の後に文を続ける。名前が英数字で終わるときは空白を挟む。 */
function then(label: string, rest: string): string {
  return /[!-~]$/.test(label) ? `${label} ${rest}` : `${label}${rest}`
}

const LUN_FIELDS = [['operational', '動作状態'], ['policy', 'ポリシー'], ['path_count', 'パス数']] as const

/**
 * パスか LUN の変化 1 件の文（事実だけ。値が切り詰められていたら中身を出さない）。
 * ``summaryOver`` は要約の 1 行にまとめるしきい値（応答の ``summary_over``）。
 */
export function pathChangeText(change: StoragePathChange, summaryOver: number): string {
  const isPath = change.key === 'path'
  if (change.kind === 'summary') {
    const removed = record(change.new_value)?.removed
    const count = typeof removed === 'number' ? removed : null
    return isPath
      ? `パスの記録が一度に ${count ?? '複数'} 本無くなった（${summaryOver} 本を超えたので 1 行にまとめています）`
      : `LUN の記録が一度に ${count ?? '複数'} 個無くなった（${summaryOver} 個を超えたので 1 行にまとめています）`
  }
  // デバイス ID の形でない値は API が返さない（device_id が null）。
  const label = isPath
    ? pathLabel(change)
    : change.device_id ? `LUN ${lunLabel(change.device_id, change.host_scoped)}` : 'ID を出さない LUN'
  if (change.kind === 'removed') return then(label, 'の記録が無くなった')
  if (change.truncated) return then(label, 'の記録が変わった（値が長いため、中身は出していません）')
  const before = record(change.old_value)
  const after = record(change.new_value)
  if (!before && after) return then(label, isPath ? `を記録した（状態 ${text(after.state)}）` : 'を記録した')
  if (before && after) {
    const diffs = isPath
      ? (before.state !== after.state ? [`状態 ${text(before.state)} → ${text(after.state)}`] : [])
      : LUN_FIELDS
        .filter(([field]) => JSON.stringify(before[field]) !== JSON.stringify(after[field]))
        .map(([field, name]) => `${name} ${text(before[field])} → ${text(after[field])}`)
    if (diffs.length > 0) return `${label}: ${diffs.join('、')}`
  }
  return then(label, 'の記録が変わった')
}
