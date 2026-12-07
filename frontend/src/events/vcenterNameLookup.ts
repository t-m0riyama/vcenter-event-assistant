/**
 * vCenter の id から名前を引く関数を返す（Issue #543 の対象の列に添える名前）。
 * vCenter が 1 台以下のときは常に `undefined`（名前を添えない）。
 * 2 台以上で名前を引けない id（削除した vCenter の行など）は、名前のある行と混ざらないよう
 * 「不明な vCenter（id の先頭 8 文字）」にする。
 */
export function vcenterNameLookup(
  vcenters: readonly { id: string; name: string }[],
): (vcenterId: string) => string | undefined {
  if (vcenters.length < 2) return () => undefined
  const byId = new Map(vcenters.map((v) => [v.id, v.name]))
  return (vcenterId) => byId.get(vcenterId) ?? `不明な vCenter（${vcenterId.slice(0, 8)}）`
}
