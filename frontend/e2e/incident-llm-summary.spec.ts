import type { Page, Response } from '@playwright/test'

import { expect, test } from './fixtures'

/**
 * インシデントの LLM の要約（Issue #555 の PR E1・E2）。機能を有効にした専用のサーバー（モックのモード、
 * 認証は無効。playwright.config.ts の llm-summary プロジェクト）で、画面から本物のプレビューと生成の API までを通す。
 * 生成はモックの LLM（材料の ID を根拠にした決まった文）を呼び、外部の LLM は呼ばない。
 *
 * プレビューはタイムラインの読み込みと同じ回数の枠（1 分あたり 20 回）を使う。認証が無効なサーバーでは全員が同じ枠を
 * 分け合うので、この spec を続けて何度も流すと 429 に当たることがある。そのときは失敗の文に状態の番号と符号が出る。
 */
const HEADERS = { 'X-Requested-With': 'XMLHttpRequest' }

/**
 * 「送る内容を確かめる」を押し、プレビューの応答を待つ。既定の 5 秒の `toBeVisible` ではなく応答そのものを待ち、
 * 失敗の応答なら状態の番号と符号（`X-VEA-Error-Code`）を失敗の文に出す。
 */
async function makePreview(page: Page, section: ReturnType<Page['getByRole']>, id: string): Promise<Response> {
  const answered = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === `/api/incidents/${id}/llm-texts/preview`)
  await section.getByRole('button', { name: '送る内容を確かめる' }).click()
  const response = await answered
  return response
}

async function expectPreviewOk(response: Response) {
  expect(response.ok(), `プレビューの応答が ${response.status()}（符号 ${response.headers()['x-vea-error-code'] ?? 'なし'}）でした`).toBe(true)
}
// 認証が無効なサーバーでは全員が同じ集計の枠（同時に 1 件）を分け合う。並べて流すと、ほかのテストの読み込みと取り合って
// 503（aggregation_busy）になるので、このファイルの中では 1 つずつ流す。
test.describe.configure({ mode: 'default' })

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
    headers: HEADERS,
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
  const section = page.getByRole('region', { name: 'LLM で要約', exact: true })
  await expect(section).toBeVisible()
  // 同じ件名を見分けられるよう、選択肢に開始の時刻と短い ID を添える。
  await expect(section.locator('option', { hasText: new RegExp(`^対応中: ${title}（開始 .+・ID ${id.slice(0, 8)}）$`) })).toHaveCount(1)
  await section.getByRole('combobox', { name: 'インシデント' }).selectOption(id)
  await expect(section.getByRole('radio', { name: '対象を絞らない' })).toBeChecked()
  await expectPreviewOk(await makePreview(page, section, id))

  const review = section.getByRole('region', { name: '送る内容の確認' })
  await expect(review).toBeVisible()
  await expect(review.getByRole('region', { name: 'LLM に送る内容' })).toBeVisible()
  await expect(review.getByRole('region', { name: 'トークンと元の名前の対応（LLM には送りません）' })).toBeVisible()
  await expect(review).toContainText('見積もりの入力トークン数')
  await expect(review).toContainText('イベントの種別は置き換えずにそのまま送ります')
  await expect(review).toContainText(`インシデント: ${title}（開始 `)
  await expect(review).toContainText('同じインシデントでは、後に作ったプレビューが前のプレビューを無効にします')
  await expect(section).toContainText('この操作では LLM に送りません。')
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

test('送る内容を確かめて LLM に送り、根拠の付いた結果を出す。保存した文は読み直しても残る', async ({ page }) => {
  const title = `E2E LLM の生成 ${Date.now()}`
  const created = await page.request.post('/api/incidents', {
    data: { title, started_at: new Date(Date.now() - 60 * 60 * 1000).toISOString() }, headers: HEADERS,
  })
  expect(created.status()).toBe(201)
  const { incident: { id } } = (await created.json()) as { incident: { id: string } }
  // モックの種のイベントを 1 件紐付ける（モックの LLM は材料の行の ID を根拠にする）。
  const events = (await (await page.request.get('/api/events?limit=1')).json()) as { items: { id: number; occurred_at: string }[] }
  expect(events.items.length, 'モックのモードの種のイベントがありません').toBe(1)
  const [event] = events.items
  const linked = await page.request.post(`/api/incidents/${id}/events`, {
    data: { items: [{ id: event.id, occurred_at: event.occurred_at }] }, headers: HEADERS,
  })
  expect(linked.ok()).toBe(true)

  const generateBodies: unknown[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === `/api/incidents/${id}/llm-texts`) {
      generateBodies.push(request.postDataJSON())
    }
  })
  const viewLoaded = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/incident-timeline/view')
  await page.goto('/#/timeline')
  await viewLoaded
  const section = page.getByRole('region', { name: 'LLM で要約', exact: true })
  await section.getByRole('combobox', { name: 'インシデント' }).selectOption(id)
  await expectPreviewOk(await makePreview(page, section, id))
  await expect(section.getByRole('region', { name: '送る内容の確認' })).toBeVisible()
  const send = section.getByRole('button', { name: 'LLM に送る' })
  await expect(section).toContainText('対応表は送りません。送った後は取り消せません。送るたびに LLM の費用がかかります。プレビューの残りは約 15 分')
  await send.click()

  const result = section.getByRole('region', { name: 'LLM の文（調査の要約）' })
  await expect(result).toBeVisible()
  // 送り終えたら、読み上げの位置を結果の見出しへ移す。
  await expect(result.getByRole('heading', { name: 'LLM の文（調査の要約）' })).toBeFocused()
  await expect(section).toContainText('この文は保存しました。保存した文は、画面を離れたり読み直したりした後も、インシデントの詳細とチャットのタブの「保存した要約」で読めます。')
  await expect(section.getByRole('region', { name: '送る内容の確認' })).toHaveCount(0)
  await expect(send).toHaveCount(0)
  await expect(result.getByRole('list', { name: '期間のまとめ' })).toContainText('（モック）')
  await expect(result).toContainText('原因を断定するものではありません')
  await expect(result).toContainText('モデル: ')
  // 根拠は紐付けたイベントの行。時刻があるのでタイムラインへのリンクになる。
  const evidenceLink = result.getByRole('link', { name: /^根拠 .*をタイムラインで見る$/ }).first()
  await expect(evidenceLink).toHaveAttribute('href', /^#\/timeline/)
  // 送るのはプレビューの ID と指紋だけ。
  expect(generateBodies).toHaveLength(1)
  expect(Object.keys(generateBodies[0] as object).sort()).toEqual(['input_sha256', 'preview_id'])

  // 根拠のリンクでタイムラインを開き直しても、結果は消えない。
  const reopened = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/incident-timeline/view')
  await evidenceLink.click()
  await reopened
  await expect(result).toBeVisible()

  // 読み直しても、保存した文はサーバーに残る（画面での表示は次のテスト）。
  await page.reload()
  const saved = (await (await page.request.get(`/api/incidents/${id}/llm-texts`)).json()) as {
    items: { id: number; kind: string; input_sha256: string }[]
  }
  expect(saved.items.map(({ kind }) => kind)).toEqual(['investigation_summary'])
  // 要点の指紋は、送ったプレビューの指紋と同じ（応答が届かなかったときに画面が探す手掛かり）。
  expect(saved.items[0].input_sha256).toBe((generateBodies[0] as { input_sha256: string }).input_sha256)
  const text = (await (await page.request.get(`/api/incidents/${id}/llm-texts/${saved.items[0].id}`)).json()) as { body: { period_summary: { text: string }[] } }
  expect(text.body.period_summary[0].text).toContain('（モック）')
})

test('保存した文をインシデントの詳細で開き、根拠の行へ移り、経過へ写す。チャットのタブにも出る', async ({ page }) => {
  const title = `E2E LLM の写し ${Date.now()}`
  const post = async <T,>(path: string, data: unknown) => {
    const response = await page.request.post(path, { data, headers: HEADERS })
    expect(response.ok(), `${path} の応答が ${response.status()} でした`).toBe(true)
    return (await response.json()) as T
  }
  const { incident: { id } } = await post<{ incident: { id: string } }>('/api/incidents', {
    title, started_at: new Date(Date.now() - 60 * 60 * 1000).toISOString(),
  })
  const { items: [event] } = (await (await page.request.get('/api/events?limit=1')).json()) as { items: { id: number; occurred_at: string }[] }
  await post(`/api/incidents/${id}/events`, { items: [{ id: event.id, occurred_at: event.occurred_at }] })

  // 詳細から、このインシデントを選んだ状態でタイムラインの「LLM で要約」を開く。
  await page.goto(`/#/incidents/${id}`)
  const viewLoaded = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/incident-timeline/view')
  await page.getByRole('button', { name: 'タイムラインの「LLM で要約」を開く' }).click()
  await viewLoaded
  const summary = page.getByRole('region', { name: 'LLM で要約', exact: true })
  await expect(summary.getByRole('combobox', { name: 'インシデント' })).toHaveValue(id)
  await expect(summary.getByRole('heading', { name: 'LLM で要約', exact: true })).toBeInViewport()
  await expect(summary.getByRole('button', { name: '送る内容を確かめる' })).toBeEnabled()
  await expectPreviewOk(await makePreview(page, summary, id))
  await summary.getByRole('button', { name: 'LLM に送る' }).click()
  await summary.getByRole('link', { name: 'インシデントの詳細で「保存した要約」を見る' }).click()

  const saved = page.getByRole('region', { name: '保存した要約', exact: true })
  await saved.getByRole('button', { name: /^文を開く: 調査の要約/ }).click()
  await saved.getByRole('button', { name: /^根拠 .+ の行へ移る$/ }).first().click()
  const row = page.locator(`li[id^="incident-${id}-event-"]`)
  await expect(row).toBeFocused()
  await expect(row).toBeInViewport()

  await saved.getByRole('button', { name: '期間のまとめを経過の入力欄へ入れる' }).click()
  const draft = page.getByRole('textbox', { name: '経過に写す文' })
  await expect(draft).toBeFocused()
  await draft.fill(`${await draft.inputValue()}\n確かめて写した。`)
  await page.getByRole('button', { name: '経過へ写す' }).click()
  const entry = page.locator(`li[id^="incident-${id}-entry-"]`, { hasText: 'LLM の文（写し）' })
  await expect(entry).toContainText('確かめて写した。')
  await expect(entry).toBeFocused()

  await page.goto('/#/chat')
  await expect(page.getByRole('region', { name: '保存した要約', exact: true })
    .getByRole('link', { name: `${title}（ID ${id.slice(0, 8)}）` })).toBeVisible()
})
