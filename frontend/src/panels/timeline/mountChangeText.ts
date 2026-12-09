import type { StorageMountChange } from '../../api/schemas'

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

/** マウントの変化 1 件の文。値が切り詰められていたり、見ていない項目だけが変わったりしたときは一般の文にする。 */
export function mountChangeText(change: StorageMountChange): string {
  if (change.kind === 'removed') return 'マウントの記録が無くなった'
  if (change.kind === 'summary') {
    const removed = record(change.new_value)?.removed
    return typeof removed === 'number' ? `マウントの記録が ${removed} 件まとめて無くなった` : 'マウントの記録が無くなった'
  }
  const before = record(change.old_value)
  const after = record(change.new_value)
  if (before && after) {
    if (before.mounted === true && after.mounted === false) return 'マウントが外れた'
    if (before.mounted === false && after.mounted === true) return 'マウントされた'
    if (after.accessible === false && before.accessible !== false) {
      const reason = after.inaccessible_reason
      return typeof reason === 'string' && reason ? `届かなくなった（${reason}）` : '届かなくなった'
    }
    if (before.accessible === false && after.accessible === true) return '届くようになった'
    if (before.accessible === false && after.accessible === false && before.inaccessible_reason !== after.inaccessible_reason) {
      // 理由は vSphere の列挙値のまま出す。
      const reason = (value: unknown) => (typeof value === 'string' && value ? value : '不明')
      return `届かないまま理由が変わった（${reason(before.inaccessible_reason)} → ${reason(after.inaccessible_reason)}）`
    }
  }
  return 'マウントの状態が変わった'
}
