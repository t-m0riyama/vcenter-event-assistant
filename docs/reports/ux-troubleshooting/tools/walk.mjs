// 障害調査の流れを実際に操作し、画面ごとの量と位置を測る（製品のソースは import しない）
import { chromium } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.BASE ?? 'http://127.0.0.1:9431'
const OUT = path.resolve('out')
fs.mkdirSync(OUT, { recursive: true })
const USER = 'audit-admin', PASS = 'audit-admin-password'
const TABS = ['概要', 'イベント', 'ログ', 'グラフ', 'ダイジェスト', '通知履歴', 'チャット', 'タイムライン', 'インシデント']

async function openMainTab(page, label) {
  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  const toggle = nav.getByRole('button', { name: /^タブを切り替え/ })
  const name = new RegExp(`^${label}(\\s|（|$)`)
  await toggle.waitFor()
  const direct = nav.getByRole('button', { name })
  if (await direct.isVisible()) { await direct.click(); return 1 }
  await toggle.click(); await nav.getByRole('menuitemradio', { name }).click(); return 2
}
async function settle(page, ms = 800) {
  try { await page.waitForLoadState('networkidle', { timeout: 8000 }) } catch {}
  await page.waitForTimeout(ms)
}
async function measure(page) {
  return page.evaluate(() => {
    const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' }
    const all = (sel) => [...document.querySelectorAll(sel)].filter(vis)
    const vh = innerHeight
    const heads = all('h1,h2,h3,h4').map((h) => ({ tag: h.tagName, text: h.innerText.replace(/\s+/g, ' ').slice(0, 60), y: Math.round(h.getBoundingClientRect().top + scrollY) }))
    const controls = all('button,a[href],input,select,textarea,summary')
    const fold = controls.filter((c) => c.getBoundingClientRect().top < vh).length
    const main = document.querySelector('main') ?? document.body
    return {
      docHeight: document.documentElement.scrollHeight, viewport: [innerWidth, vh],
      screens: +(document.documentElement.scrollHeight / vh).toFixed(1),
      hScroll: document.documentElement.scrollWidth > innerWidth,
      controls: controls.length, controlsAboveFold: fold,
      chars: main.innerText.replace(/\s/g, '').length,
      heads,
    }
  })
}

const browser = await chromium.launch()
const login = async () => {
  const ctx = await browser.newContext()
  const page = await ctx.newPage()
  await page.goto(BASE + '/')
  await page.getByLabel('ユーザー名').fill(USER)
  await page.getByLabel('パスワード').fill(PASS)
  await page.getByRole('button', { name: 'ログイン' }).click()
  await page.getByRole('button', { name: /アカウントメニュー/ }).waitFor()
  const s = await ctx.storageState(); await ctx.close(); return s
}
const state = await login()
const result = { tabs: {}, scenarios: {} }

for (const vp of [{ n: '1440', width: 1440, height: 900 }, { n: '1366', width: 1366, height: 768 }, { n: '390', width: 390, height: 844 }]) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: vp.width, height: vp.height }, locale: 'ja-JP', timezoneId: 'Asia/Tokyo' })
  const page = await ctx.newPage()
  await page.goto(BASE + '/'); await settle(page)
  for (const tab of TABS) {
    const clicks = await openMainTab(page, tab); await settle(page, tab === 'タイムライン' ? 2500 : 800)
    const m = await measure(page); m.clicksToOpen = clicks
    result.tabs[`${tab}_${vp.n}`] = m
    await page.screenshot({ path: path.join(OUT, `${tab}_${vp.n}.png`) })
    if (vp.n === '1440') {
      await page.screenshot({ path: path.join(OUT, `${tab}_${vp.n}_full.png`), fullPage: true })
      fs.writeFileSync(path.join(OUT, `${tab}_${vp.n}.txt`), await page.locator('body').innerText())
    }
  }
  await ctx.close()
}

// シナリオ: 概要の要注意イベントからタイムラインへ
{
  const ctx = await browser.newContext({ storageState: state, viewport: { width: 1440, height: 900 }, locale: 'ja-JP', timezoneId: 'Asia/Tokyo' })
  const page = await ctx.newPage()
  await page.goto(BASE + '/'); await settle(page)
  const link = page.locator('.panel:visible').first().getByRole('link', { name: /タイムライン/ }).first()
  result.scenarios.summaryLinkY = Math.round((await link.boundingBox())?.y ?? -1)
  await link.click(); await settle(page, 2500)
  result.scenarios.summaryToTimeline = { url: page.url().replace(BASE, ''), ...(await measure(page)) }
  await page.screenshot({ path: path.join(OUT, 'S1_timeline_from_summary.png') })
  await page.screenshot({ path: path.join(OUT, 'S1_timeline_from_summary_full.png'), fullPage: true })
  fs.writeFileSync(path.join(OUT, 'S1_timeline_from_summary.txt'), await page.locator('body').innerText())
  await ctx.close()
}
fs.writeFileSync(path.join(OUT, 'result.json'), JSON.stringify(result, null, 2))
for (const [k, v] of Object.entries(result.tabs)) console.log(k, 'h=' + v.docHeight, 'screens=' + v.screens, 'controls=' + v.controls, 'fold=' + v.controlsAboveFold, 'chars=' + v.chars, 'hScroll=' + v.hScroll, 'clicks=' + v.clicksToOpen)
console.log('S1', JSON.stringify({ ...result.scenarios.summaryToTimeline, heads: undefined }), 'linkY', result.scenarios.summaryLinkY)
await browser.close()
