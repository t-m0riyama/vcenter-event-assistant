import path from 'node:path'
import { OUT, SEED, writeJson, launch, login, newCtx, openMainTab, settle, VIEWPORTS } from './common.mjs'
const b = await launch(); const st = await login(b, SEED); const vp = VIEWPORTS[1]
const res = {}
{ // UX-004
  const ctx = await newCtx(b, { state: st, viewport: vp }); const page = await ctx.newPage()
  let n = 0; page.on('request', (r) => { if (/\/api\/events(\?|$)/.test(r.url())) n++ })
  await page.goto(SEED + '/'); await settle(page)
  await page.route('**/api/events**', (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"x"}' }))
  await openMainTab(page, 'イベント'); await settle(page)
  const afterFail = n
  await page.unroute('**/api/events**')
  await openMainTab(page, '概要'); await settle(page); await openMainTab(page, 'イベント'); await settle(page)
  res.ux004_requests_on_tab_roundtrip = n - afterFail
  res.ux004_rows_after_roundtrip = await page.locator('.panel:visible tbody tr').count()
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('表示件数').selectOption('100'); await settle(page)
  res.ux004_rows_after_page_size_change = await page.locator('.panel:visible tbody tr').count()
  res.ux004_alert_after_page_size_change = await page.locator('[role=alert]:visible').allInnerTexts()
  await page.screenshot({ path: path.join(OUT, 'screenshots/states/S03-error-500-events_recover-page-size.png') })
  await ctx.close()
}
{ // UX-019
  const ctx = await newCtx(b, { state: st, viewport: vp }); const page = await ctx.newPage()
  await page.goto(SEED + '/'); await settle(page); await openMainTab(page, 'チャット'); await settle(page)
  await page.evaluate(() => { document.activeElement?.blur(); scrollTo(0, 0) })
  const hits = []
  for (let i = 0; i < 80; i++) {
    await page.keyboard.press('Tab')
    const info = await page.evaluate(() => { const e = document.activeElement; return e ? { cls: String(e.className), tag: e.tagName, type: e.getAttribute('type') } : null })
    if (info?.cls.includes('chat-panel__attachment-input')) hits.push(i + 1)
  }
  res.ux019_tab_stops_on_attachment_input = hits
  await ctx.close()
}
await b.close()
console.log(JSON.stringify(res, null, 2))
writeJson(path.join(OUT, 'accessibility/verify-ux004-ux019.json'), res)
