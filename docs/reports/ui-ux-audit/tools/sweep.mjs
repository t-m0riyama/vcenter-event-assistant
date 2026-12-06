// 全画面 × 3 解像度 × 明暗：スクショ・axe・計測・表記
import path from 'node:path'
import { OUT, SEED, EMPTY, VIEWPORTS, MAIN_TABS, SETTINGS_TABS, ensureDir, writeJson, launch, login, newCtx, openMainTab, openSettingsTab, settle, runAxe, measure, collectTexts } from './common.mjs'

const which = process.argv[2] ?? 'seed' // seed | empty
const base = which === 'seed' ? SEED : EMPTY
const themes = which === 'seed' ? ['light', 'dark'] : ['light']
const vps = which === 'seed' ? VIEWPORTS : VIEWPORTS.filter((v) => v.name === '1440')
const shotDir = ensureDir(path.join(OUT, 'screenshots', which === 'seed' ? 'screens' : 'empty'))
const axeDir = ensureDir(path.join(OUT, 'accessibility', 'axe', which))
const results = []
const texts = {}

const slug = (s) => ({ '概要': 'summary', 'イベント': 'events', 'ログ': 'logs', 'グラフ': 'metrics', 'ダイジェスト': 'digests', '通知履歴': 'alerts-history', 'チャット': 'chat', 'タイムライン': 'timeline', 'インシデント': 'incidents', '設定': 'settings', '一般': 'general', 'vCenter': 'vcenters', 'スコアルール': 'score-rules', 'イベント種別ガイド': 'event-type-guides', 'アラート': 'alerts', 'プラグイン': 'plugins', '診断': 'diagnostics', 'ユーザー': 'users', '認証ディレクトリ': 'directories' }[s] ?? s)

const browser = await launch()
const state = await login(browser, base)
const screens = [
  ...MAIN_TABS.filter((t) => t !== '設定').map((t) => ({ id: slug(t), main: t })),
  ...SETTINGS_TABS.map((t) => ({ id: 'settings-' + slug(t), main: '設定', sub: t })),
]

// ログイン画面（未ログイン）
for (const theme of themes) for (const vp of vps) {
  const ctx = await newCtx(browser, { state: undefined, viewport: vp, theme })
  const page = await ctx.newPage()
  await page.goto(base + '/'); await page.getByLabel('ユーザー名').waitFor(); await settle(page, 300)
  const key = `login_${vp.name}_${theme}`
  await page.screenshot({ path: path.join(shotDir, key + '.png') })
  const axe = await runAxe(page); writeJson(path.join(axeDir, key + '.json'), axe)
  results.push({ key, screen: 'login', viewport: vp.name, theme, measure: await measure(page), axe: axe.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })) })
  await ctx.close()
}

for (const theme of themes) for (const vp of vps) {
  const ctx = await newCtx(browser, { state, viewport: vp, theme })
  const page = await ctx.newPage()
  const consoleErrors = []
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200)) })
  await page.goto(base + '/'); await settle(page)
  for (const s of screens) {
    consoleErrors.length = 0
    await openMainTab(page, s.main)
    if (s.sub) {
      const btn = page.locator('nav.settings-subtabs').getByRole('button', { name: s.sub, exact: true })
      if (!(await btn.isVisible())) { results.push({ key: `${s.id}_${vp.name}_${theme}`, screen: s.id, skipped: 'サブタブが表示されない' }); continue }
      await openSettingsTab(page, s.sub)
    }
    await settle(page)
    await page.evaluate(() => window.scrollTo(0, 0))
    const key = `${s.id}_${vp.name}_${theme}`
    await page.screenshot({ path: path.join(shotDir, key + '.png') })
    if (vp.name === '1440' && theme === 'light') await page.screenshot({ path: path.join(shotDir, key + '_full.png'), fullPage: true })
    const axe = await runAxe(page); writeJson(path.join(axeDir, key + '.json'), axe)
    const m = await measure(page)
    if (vp.name === '1440' && theme === 'light') texts[s.id] = await collectTexts(page)
    results.push({ key, screen: s.id, viewport: vp.name, theme, measure: m, axe: axe.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })), consoleErrors: [...consoleErrors] })
    console.log(key, 'axe', axe.violations.map((v) => `${v.id}(${v.nodes.length})`).join(' ') || '-', 'hscroll', m.horizontalScroll, '<44', m.under44Count, '<24', m.under24Count, 'trunc', m.truncatedCount)
  }
  await ctx.close()
}
await browser.close()
writeJson(path.join(OUT, 'accessibility', `sweep-${which}.json`), results)
if (Object.keys(texts).length) writeJson(path.join(OUT, 'accessibility', `texts-${which}.json`), texts)
