import { expect, test } from './fixtures'

/**
 * インシデントの LLM の要約の送る内容の確認（Issue #555 の PR E1）。機能を有効にした専用のサーバー（モックのモード、
 * 認証は無効。playwright.config.ts の llm-summary プロジェクト）で、画面から本物のプレビューの API までを通す。
 * プレビューは外部の LLM を呼ばない。
 */
test.beforeAll(async ({ request }) => {
  // 向け先が、機能を有効にして認証を無効にしたサーバーかを確かめる（別のサーバーにつながっていたら分かる文で落とす）。
  const config = (await (await request.get('/api/config')).json()) as { incident_llm_summary_available?: boolean }
  expect(config.incident_llm_summary_available, 'LLM の要約が使えるサーバーではありません（E2E_LLM_PORT の向け先を確かめる）').toBe(true)
  const me = (await (await request.get('/api/auth/me')).json()) as { auth_enabled?: boolean }
  expect(me.auth_enabled, '認証が有効なサーバーです（E2E_LLM_PORT の向け先を確かめる）').toBe(false)
})

test('タイムラインでインシデントを選び、送る内容と対応表を確かめ、対象を絞ると作り直す', async ({ page }) => {
  const title = `E2E LLM の要約 ${Date.now()}`
  const startedAt = new Date(Date.now() - 60 * 60 * 1000).toISOString()
  const created = await page.request.post('/api/incidents', {
    data: { title, started_at: startedAt },
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  expect(created.status()).toBe(201)
  const { incident: { id } } = (await created.json()) as { incident: { id: string } }

  const bodies: unknown[] = []
  page.on('request', (request) => {
    if (new URL(request.url()).pathname === `/api/incidents/${id}/llm-texts/preview`) bodies.push(request.postDataJSON())
  })
  // プレビューはタイムラインの読み込みと同じ利用者ごとの集計の枠を使うので、読み込みが終わってから押す（途中だと 503）。
  const viewLoaded = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/incident-timeline/view')
  await page.goto('/#/timeline')
  await viewLoaded
  const section = page.getByRole('region', { name: 'LLM で要約（送る内容の確認）' })
  await expect(section).toBeVisible()
  // 同じ件名を見分けられるよう、選択肢に開始の時刻と短い ID を添える。
  await expect(section.locator('option', { hasText: new RegExp(`^対応中: ${title}（開始 .+・ID ${id.slice(0, 8)}）$`) })).toHaveCount(1)
  await section.getByRole('combobox', { name: 'インシデント' }).selectOption(id)
  await expect(section.getByRole('radio', { name: '対象を絞らない' })).toBeChecked()
  await section.getByRole('button', { name: '送る内容を確かめる' }).click()

  const review = section.getByRole('region', { name: '送る内容の確認' })
  await expect(review).toBeVisible()
  await expect(review.getByRole('region', { name: 'LLM に送る内容' })).toBeVisible()
  await expect(review.getByRole('region', { name: 'トークンと元の名前の対応（LLM には送りません）' })).toBeVisible()
  await expect(review).toContainText('見積もりの入力トークン数')
  await expect(review).toContainText('イベントの種別は置き換えずにそのまま送ります')
  await expect(review).toContainText(`インシデント: ${title}（開始 `)
  await expect(review).toContainText('同じインシデントでは、後に作ったプレビューが前のプレビューを無効にします')
  await expect(section).toContainText('この操作では LLM に送りません。この版では、まだ生成できません。')
  // 要求は種類と範囲だけで、対応表は送らない。
  expect(bodies).toEqual([{ kind: 'investigation_summary', target_scope: 'all' }])

  // 紐付けた対象が無いので、絞ると作り直して符号ごとの文を出し、古いプレビューは残さない。
  await section.getByRole('radio', { name: '紐付いた対象に絞る' }).check()
  await expect(section.getByRole('alert')).toContainText('紐付いた対象がありません')
  await expect(review).toHaveCount(0)
  expect(bodies).toEqual([
    { kind: 'investigation_summary', target_scope: 'all' },
    { kind: 'investigation_summary', target_scope: 'linked' },
  ])
})
