import { readFile } from 'node:fs/promises'
import { expect, test } from './fixtures'

test('インシデントの詳細から調査資料を Markdown で出力できる（Issue #548）', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vea.displayTimeZone', 'Asia/Tokyo'))
  // 作るのは API で済ませ、確かめるのは詳細のボタンから本物の出力 API までの流れだけにする。
  const title = `E2E 出力 ${Date.now()}`
  const created = await page.request.post('/api/incidents', {
    data: { title },
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  expect(created.status()).toBe(201)
  const { incident: { id } } = (await created.json()) as { incident: { id: string } }

  await page.goto(`/#/incidents/${id}`)
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  let exportUrl: URL | null = null
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname === `/api/incidents/${id}/export`) exportUrl = url
  })
  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('button', { name: 'インシデントの調査資料を Markdown で出力' }).click()
  const download = await downloadPromise
  expect(await download.failure()).toBeNull()
  expect(download.suggestedFilename()).toMatch(new RegExp(`^incident-\\d{8}-\\d{6}-${id.slice(0, 8)}\\.md$`))
  const text = await readFile((await download.path())!, 'utf8')
  expect(text).toContain('# インシデント 調査資料')
  expect(text).toContain(title)
  expect(text).toContain('## 経過')
  expect(exportUrl).not.toBeNull()
  expect(exportUrl!.searchParams.get('format')).toBe('md')
  expect(exportUrl!.searchParams.get('time_zone')).toBe('Asia/Tokyo')
  await expect(page.getByText('調査資料のダウンロードを開始しました。')).toBeVisible()
})
