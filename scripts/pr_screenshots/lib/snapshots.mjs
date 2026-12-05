// 写真の場面で使う、シードのスナップショットの選び方。
// 名前を正規表現で探すと、同じ名前を含むほかのボタンにも当たり、strict mode で止まる（PR #491・#492）。
// シードのスナップショット（screenshot_e2e_seed.py の operator_note）は、ここの関数で完全一致で選ぶ。

export const SEEDED_SNAPSHOT_NOTE = 'デモ: ホスト切断を調べたときのタイムライン'

/** タイムラインの「スナップショット」の欄。 */
export const snapshotSection = (page) => page.getByRole('region', { name: 'スナップショット', exact: true })

/** スナップショットの一覧にある、シードのスナップショットのボタン。一覧は開いておく。 */
export const seededSnapshot = (page) =>
  snapshotSection(page).getByRole('button', { name: SEEDED_SNAPSHOT_NOTE, exact: true })

/** スナップショットの一覧を開き、シードのスナップショットを開く。 */
export async function openSeededSnapshot(page) {
  await snapshotSection(page).getByRole('button', { name: 'スナップショット', exact: true }).click()
  await seededSnapshot(page).click()
}
