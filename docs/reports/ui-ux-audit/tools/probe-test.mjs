import fs from 'node:fs'
import { OUT, SEED, launch, login, newCtx, openMainTab, openSettingsTab, settle, VIEWPORTS } from './common.mjs'
const b = await launch(); const st = await login(b, SEED)
const ctx = await newCtx(b, { state: st, viewport: VIEWPORTS[1] }); const page = await ctx.newPage()
const got = []
page.on('dialog', async (d) => { got.push({ type: d.type(), message: d.message() }); await d.dismiss() })
page.on('response', (r) => { if (r.url().includes('/test')) r.text().then((t)=>got.push({ status: r.status(), url: r.url().replace(SEED,''), body: t.slice(0,300) })) })
await page.goto(SEED + '/'); await settle(page); await openMainTab(page,'設定'); await openSettingsTab(page,'vCenter'); await settle(page)
await page.locator('.panel:visible').first().getByRole('button', { name: '接続テスト' }).first().click()
await page.waitForTimeout(6000); got.push({ visibleAlerts: await page.locator('[role=alert]:visible').allInnerTexts() }); await page.screenshot({ path: OUT + '/screenshots/states/S12-success-connection-test_after6s.png' })
console.log(JSON.stringify(got, null, 2))
fs.writeFileSync(OUT + '/accessibility/connection-test-dialog.json', JSON.stringify(got, null, 2))
await b.close()
