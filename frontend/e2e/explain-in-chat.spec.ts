import { expect, test } from './fixtures'
import { openMainTab } from './helpers'

/** イベントの行の「解説」から、下書きの入ったチャットを開く（Issue #557）。LLM への送信は利用者が押すまで出さない。 */
const VC = '0f6f3d1e-5b0a-4d55-9d43-5a1f1b0e5557'
const EVENT = {
  id: 557,
  vcenter_id: VC,
  occurred_at: '2026-12-09T01:00:00Z',
  event_type: 'vim.event.HostConnectionLostEvent',
  message: 'Host esx-557.example.local is not responding',
  severity: 'error',
  notable_score: 80,
  entity_name: 'esx-557.example.local',
  entity_type: 'HostSystem',
  entity_moid: 'host-557',
  user_comment: '運用メモの本文',
  type_guide: null,
}

test('イベントの行から 1 回の操作で、種別・対象・時刻の入った下書きと前後の期間でチャットが開き、送信の通信は出ない', async ({ page }) => {
  const llmRequests: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    // 送信（POST /api/chat）とプレビュー（POST /api/chat/preview）だけを数える
    if (request.method() === 'POST' && (path === '/api/chat' || path === '/api/chat/preview')) llmRequests.push(path)
  })
  await page.route('**/api/vcenters', (route) => route.fulfill({ json: [{ id: VC, name: 'vc-557' }] }))
  await page.route('**/api/events?**', (route) => route.fulfill({ json: { items: [EVENT], total: 1 } }))

  await page.goto('/')
  await openMainTab(page, 'イベント')
  const row = page.locator('main .panel:visible .events-list tbody tr').filter({ hasText: 'esx-557.example.local' })
  const button = row.getByRole('button', { name: /vim\.event\.HostConnectionLostEvent・esx-557\.example\.local（.+）をチャットで説明させる/ })
  await expect(button).toHaveText('解説')
  await button.click()

  await expect(page).toHaveURL(/#\/chat/)
  const draft = page.getByPlaceholder('質問を入力…')
  await expect(draft).toHaveValue(/- 種別: vim\.event\.HostConnectionLostEvent/)
  await expect(draft).toHaveValue(/- 対象: esx-557\.example\.local/)
  await expect(draft).toHaveValue(/- 時刻: /)
  await expect(draft).not.toHaveValue(/運用メモの本文|is not responding/)
  await expect(draft).toBeFocused()
  await expect(page.getByRole('note', { name: '出来事の説明の下書き' })).toContainText('送信するまで LLM には送りません。')
  await expect(page.getByRole('combobox', { name: /vCenter/ })).toHaveValue(VC)

  // 送る期間は、利用者がプレビューを押したときの要求の本文で確かめる（LLM まで届かないよう、要求はここで止める）
  let previewBody: Record<string, unknown> | null = null
  await page.route('**/api/chat/preview', async (route) => {
    previewBody = route.request().postDataJSON() as Record<string, unknown>
    await route.fulfill({ status: 500, json: { detail: 'stop' } })
  })
  // ここまでに送信・プレビューの通信は出ていない（下の、利用者が押した後の記録が最初の 1 件であることでも確かめる）
  expect(llmRequests).toEqual([])

  // 利用者が押したときに初めて出る（期間は前後 30 分）
  await page.getByRole('button', { name: 'プレビュー' }).click()
  await expect.poll(() => previewBody).not.toBeNull()
  expect(previewBody).toMatchObject({ from: '2026-12-09T00:30:00.000Z', to: '2026-12-09T01:30:00.000Z', vcenter_id: VC })
  // 対象の名前は、集計に出なくても匿名化するよう別の項目で渡す
  expect(previewBody).toMatchObject({ anonymize_entity_names: ['esx-557.example.local'] })
  // 記録の最初で唯一の要求が、利用者の押したプレビュー。送信（/api/chat）は 1 件も出ていない
  expect(llmRequests).toEqual(['/api/chat/preview'])
  expect(llmRequests.filter((p) => p === '/api/chat')).toHaveLength(0)
})
