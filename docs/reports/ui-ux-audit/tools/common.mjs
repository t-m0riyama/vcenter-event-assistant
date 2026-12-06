// UI/UX 監査用の共通処理（製品のソースは import しない）
import { chromium } from 'playwright'
import AxeBuilder from '@axe-core/playwright'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const OUT = process.env.AUDIT_OUT ?? path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const SEED = 'http://127.0.0.1:9411'
export const EMPTY = 'http://127.0.0.1:9412'
export const USER = 'audit-admin'
export const PASS = 'audit-admin-password'
export const VIEWPORTS = [
  { name: '1920', width: 1920, height: 1080 },
  { name: '1440', width: 1440, height: 900 },
  { name: '1366', width: 1366, height: 768 },
]
export const MAIN_TABS = ['概要', 'イベント', 'ログ', 'グラフ', 'ダイジェスト', '通知履歴', 'チャット', 'タイムライン', 'インシデント', '設定']
export const SETTINGS_TABS = ['一般', 'vCenter', 'スコアルール', 'イベント種別ガイド', 'アラート', 'プラグイン', '診断', 'ユーザー', '認証ディレクトリ', 'チャット']
export const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']

export function ensureDir(p) { fs.mkdirSync(p, { recursive: true }); return p }
export function writeJson(p, data) { ensureDir(path.dirname(p)); fs.writeFileSync(p, JSON.stringify(data, null, 2)) }

export async function launch() { return chromium.launch() }

/** ログインして storageState を返す */
export async function login(browser, base) {
  const ctx = await browser.newContext()
  const page = await ctx.newPage()
  await page.goto(base + '/')
  await page.getByLabel('ユーザー名').fill(USER)
  await page.getByLabel('パスワード').fill(PASS)
  await page.getByRole('button', { name: 'ログイン' }).click()
  await page.getByRole('button', { name: /アカウントメニュー/ }).waitFor()
  const state = await ctx.storageState()
  await ctx.close()
  return state
}

export async function newCtx(browser, { state, viewport, theme = 'light' }) {
  const ctx = await browser.newContext({ storageState: state, viewport: { width: viewport.width, height: viewport.height }, locale: 'ja-JP', timezoneId: 'Asia/Tokyo' })
  await ctx.addInitScript((t) => { try { localStorage.setItem('vea.theme', t) } catch {} }, theme)
  return ctx
}

/** frontend/e2e/helpers.ts の openMainTab と同じ手順（写し） */
export async function openMainTab(page, label) {
  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  const toggle = nav.getByRole('button', { name: /^タブを切り替え/ })
  const name = new RegExp(`^${label}(\\s|（|$)`)
  await toggle.waitFor()
  const direct = nav.getByRole('button', { name })
  if (await direct.isVisible()) await direct.click()
  else { await toggle.click(); await nav.getByRole('menuitemradio', { name }).click() }
}

export async function openSettingsTab(page, label) {
  await page.locator('nav.settings-subtabs').getByRole('button', { name: label, exact: true }).click()
}

export async function settle(page, ms = 600) {
  try { await page.waitForLoadState('networkidle', { timeout: 8000 }) } catch {}
  await page.waitForTimeout(ms)
  await page.evaluate(() => { const a = document.activeElement; if (a instanceof HTMLElement) a.blur() })
}

export async function runAxe(page) {
  const r = await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze()
  return {
    url: r.url, testEngine: r.testEngine,
    violations: r.violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, helpUrl: v.helpUrl, tags: v.tags,
      nodes: v.nodes.map((n) => ({ target: n.target, html: n.html.slice(0, 300), summary: n.failureSummary })) })),
    incomplete: r.incomplete.map((v) => ({ id: v.id, impact: v.impact, help: v.help, count: v.nodes.length })),
    passes: r.passes.length,
  }
}

/** 寸法の計測：横スクロール・小さい操作部品・切れた文字 */
export async function measure(page) {
  return page.evaluate(() => {
    const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && el.closest('[hidden]') === null }
    const label = (el) => (el.getAttribute('aria-label') || el.textContent || el.getAttribute('title') || el.getAttribute('name') || el.tagName).trim().replace(/\s+/g, ' ').slice(0, 60)
    const sel = (el) => { let s = el.tagName.toLowerCase(); if (el.id) s += '#' + el.id; if (el.className && typeof el.className === 'string') s += '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.'); return s }
    const doc = document.documentElement
    const interactive = [...document.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=menuitemradio], [role=checkbox]')].filter(vis)
    const small = interactive.map((el) => { const r = el.getBoundingClientRect(); return { sel: sel(el), label: label(el), w: Math.round(r.width), h: Math.round(r.height) } })
    const under44 = small.filter((x) => x.h < 44 && !/^input/.test(x.sel) || false)
    const under24 = small.filter((x) => x.h < 24 || x.w < 24)
    const truncated = [...document.querySelectorAll('body *')].filter((el) => {
      if (!vis(el)) return false
      const s = getComputedStyle(el)
      return s.textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth + 1
    }).map((el) => ({ sel: sel(el), text: label(el), title: el.getAttribute('title') }))
    const overflowX = [...document.querySelectorAll('body *')].filter((el) => {
      if (!vis(el)) return false
      const r = el.getBoundingClientRect()
      return r.right > window.innerWidth + 1 && getComputedStyle(el).position !== 'fixed'
    }).slice(0, 20).map((el) => ({ sel: sel(el), right: Math.round(el.getBoundingClientRect().right) }))
    return {
      viewport: { w: window.innerWidth, h: window.innerHeight },
      docScrollWidth: doc.scrollWidth, docClientWidth: doc.clientWidth, docScrollHeight: doc.scrollHeight,
      horizontalScroll: doc.scrollWidth > doc.clientWidth,
      interactiveCount: interactive.length,
      under44Count: under44.length, under44: under44.slice(0, 40),
      under24Count: under24.length, under24: under24.slice(0, 40),
      truncated: truncated.slice(0, 30), truncatedCount: truncated.length,
      offscreenRight: overflowX,
    }
  })
}

/** 表記の収集：見出し・ボタン・ラベル */
export async function collectTexts(page) {
  return page.evaluate(() => {
    const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && el.closest('[hidden]') === null }
    const t = (el) => (el.textContent || '').trim().replace(/\s+/g, ' ')
    const pick = (q) => [...new Set([...document.querySelectorAll(q)].filter(vis).map(t).filter(Boolean))]
    return {
      headings: pick('h1,h2,h3,h4'),
      buttons: pick('button, [role=button]'),
      labels: pick('label, legend, th'),
      placeholders: [...new Set([...document.querySelectorAll('[placeholder]')].filter(vis).map((e) => e.getAttribute('placeholder')))],
    }
  })
}
