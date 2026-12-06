// 業務シナリオの操作回数・残りの入力エラー・一覧の表示密度
import path from 'node:path'
import { OUT, SEED, ensureDir, writeJson, launch, login, newCtx, openMainTab, openSettingsTab, settle, VIEWPORTS } from './common.mjs'

const dir = ensureDir(path.join(OUT, 'screenshots', 'scenarios'))
const vp = VIEWPORTS.find((v) => v.name === '1440')
const out = []
const browser = await launch()
const state = await login(browser, SEED)

async function scenario(id, title, fn) {
  const ctx = await newCtx(browser, { state, viewport: vp })
  const page = await ctx.newPage()
  page.on('dialog', async (d) => { rec.dialogs.push(d.message().slice(0, 200)); await d.accept() })
  const rec = { id, title, ok: true, clicks: 0, keys: 0, steps: [], shots: [], dialogs: [], notes: [] }
  const c = async (locator, label) => { await locator.click(); rec.clicks++; rec.steps.push('クリック: ' + label) }
  const type = async (locator, text, label) => { await locator.fill(text); rec.keys++; rec.steps.push('入力: ' + label) }
  const shot = async (name, opts = {}) => { const p = path.join(dir, `${id}_${name}.png`); await page.screenshot({ path: p, ...opts }); rec.shots.push(path.relative(OUT, p)) }
  try { await fn({ page, c, type, shot, rec, note: (n) => rec.notes.push(n) }) } catch (e) { rec.ok = false; rec.error = String(e).slice(0, 300); try { await shot('error') } catch {} }
  out.push(rec); console.log(id, rec.ok ? 'ok' : 'NG ' + rec.error, 'clicks', rec.clicks, 'inputs', rec.keys, rec.notes.join(' | ').slice(0, 300))
  await ctx.close()
}

// A: イベント一覧から要注意イベントを既存インシデントに追加する
await scenario('A-event-to-incident', 'イベントを既存のインシデントに追加', async ({ page, c, shot, note, rec }) => {
  await page.goto(SEED + '/'); await settle(page)
  await c(page.getByRole('navigation', { name: 'メインタブ' }).getByRole('button', { name: /^イベント/ }), 'イベント タブ'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await c(panel.getByRole('button', { name: 'インシデントに追加' }).first().or(panel.getByRole('link', { name: 'インシデントに追加' }).first()), 'インシデントに追加'); await page.waitForTimeout(600)
  const dlg = page.locator('dialog[open]')
  await shot('dialog')
  const sel = dlg.getByLabel('追加先')
  note('追加先の既定: ' + await sel.inputValue())
  if ((await sel.inputValue()) !== 'existing') { await sel.selectOption('existing'); /* select 操作 */ }
  await page.waitForTimeout(400)
  const target = dlg.locator('select').nth(1)
  note('未解決の選択肢: ' + JSON.stringify(await target.locator('option').allInnerTexts()))
  await target.selectOption({ label: 'デモ: ホスト接続が断続的に切断' }); rec.keys++; rec.steps.push('選択: 追加先のインシデント')
  await c(dlg.getByRole('button', { name: /^追加|インシデントに追加$/ }).last(), '追加（確定）'); await settle(page)
  await shot('done')
  note('ダイアログの表示: ' + (await dlg.innerText().catch(() => '')).replace(/\n/g, ' / ').slice(0, 200))
})

// B: 概要の要注意から、タイムラインで手掛かりを確認する
await scenario('B-summary-to-timeline', '概要の要注意からタイムラインの手掛かりを見る', async ({ page, c, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await c(panel.getByRole('link', { name: /タイムライン/ }).first(), '概要の表の「タイムライン」'); await settle(page)
  await shot('timeline')
  note('URL: ' + page.url().replace(SEED, ''))
  const steps = page.getByRole('list').filter({ hasText: '手掛かりを見つける' }).first()
  await c(page.getByRole('button', { name: '手掛かりを見る', exact: true }).first(), '手掛かりを見る'); await settle(page)
  await shot('clues')
  note('表示後のスクロール位置 y=' + await page.evaluate(() => Math.round(scrollY)) + ' / 文書の高さ ' + await page.evaluate(() => document.documentElement.scrollHeight))
})

// C: インシデントを開き、調査資料を出力する
await scenario('C-incident-export', 'インシデントを開いて内容を確認する', async ({ page, c, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  await c(nav.getByRole('button', { name: /^タブを切り替え/ }), '「…」メニュー'); await page.waitForTimeout(300)
  await shot('overflow-menu')
  await c(nav.getByRole('menuitemradio', { name: /^インシデント/ }), 'インシデント'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await c(panel.getByRole('link').first().or(panel.getByRole('button', { name: /デモ/ }).first()), '先頭のインシデント'); await settle(page)
  await shot('detail', { fullPage: true })
  note('詳細の見出し: ' + JSON.stringify(await page.locator('.panel:visible h2, .panel:visible h3').allInnerTexts()).slice(0, 300))
})

// D: 設定の vCenter に到達するまで
await scenario('D-reach-settings', '設定の vCenter を開く', async ({ page, c, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  note('メインタブで直接見えるボタン: ' + JSON.stringify(await nav.locator('button:visible').allInnerTexts()))
  await c(nav.getByRole('button', { name: /^タブを切り替え/ }), '「…」メニュー'); await page.waitForTimeout(300)
  await c(nav.getByRole('menuitemradio', { name: /^設定/ }), '設定'); await settle(page)
  await c(page.locator('nav.settings-subtabs').getByRole('button', { name: 'vCenter', exact: true }), 'vCenter'); await settle(page)
  note('設定を開いた後の「…」の aria-label: ' + await nav.getByRole('button', { name: /^タブを切り替え/ }).getAttribute('aria-label'))
  note('設定を開いた後の「…」の表示テキスト: ' + JSON.stringify(await nav.getByRole('button', { name: /^タブを切り替え/ }).innerText()))
})

// E: 残りの入力エラー（アラートルールの名前なし）
await scenario('E-input-alert-rule-empty', 'アラートルールを名前なしで追加', async ({ page, c, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'アラート'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  const add = panel.getByRole('button', { name: '追加', exact: true }).first()
  await add.scrollIntoViewIfNeeded()
  note('名前が空のときの追加ボタンの disabled: ' + await add.isDisabled())
  if (!(await add.isDisabled())) { await c(add, '追加'); await page.waitForTimeout(800) }
  await shot('after')
  note('alert: ' + JSON.stringify(await page.locator('[role=alert]:visible').allInnerTexts()))
  note('検証メッセージ: ' + JSON.stringify(await panel.locator('input:invalid, select:invalid').evaluateAll((els) => els.map((e) => (e.labels?.[0]?.textContent || e.name) + ':' + e.validationMessage))))
  note('理由の表示（title/aria-describedby）: ' + JSON.stringify([await add.getAttribute('title'), await add.getAttribute('aria-describedby')]))
})

// F: ユーザー作成の不一致メッセージの関連付け
await scenario('F-user-mismatch-a11y', 'パスワード不一致の理由と入力欄の関連付け', async ({ page, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'ユーザー'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('初期パスワード', { exact: true }).fill('abcdefgh12345'); await panel.getByLabel('初期パスワード（確認）').fill('different-pass')
  const conf = panel.getByLabel('初期パスワード（確認）')
  note('確認欄の aria-invalid / aria-describedby: ' + JSON.stringify([await conf.getAttribute('aria-invalid'), await conf.getAttribute('aria-describedby')]))
  const msg = panel.getByText('パスワードが一致しません。')
  const mb = await msg.boundingBox(); const cb = await conf.boundingBox()
  note(`メッセージの位置 x=${Math.round(mb.x)} y=${Math.round(mb.y)} / 確認欄 x=${Math.round(cb.x)} y=${Math.round(cb.y)}`)
  note('メッセージの role/aria-live: ' + JSON.stringify(await msg.evaluate((e) => [e.getAttribute('role'), e.getAttribute('aria-live'), e.closest('[aria-live]')?.getAttribute('aria-live') ?? null])))
})

// G: 一覧の表示密度（イベント・ログ）を解像度ごとに計測
for (const v of VIEWPORTS) {
  await (async () => {
    const ctx = await newCtx(browser, { state, viewport: v }); const page = await ctx.newPage()
    await page.goto(SEED + '/'); await settle(page)
    const res = { id: 'G-density-' + v.name, viewport: v.name }
    for (const [tab, sel] of [['イベント', 'tbody tr'], ['ログ', 'tbody tr']]) {
      await openMainTab(page, tab); await settle(page)
      res[tab] = await page.evaluate((s) => {
        const rows = [...document.querySelectorAll('.panel:not([hidden]) ' + s)].filter((r) => r.getBoundingClientRect().height > 0 && r.closest('[hidden]') === null)
        const inView = rows.filter((r) => { const b = r.getBoundingClientRect(); return b.top >= 0 && b.bottom <= innerHeight })
        const hs = rows.map((r) => Math.round(r.getBoundingClientRect().height))
        const first = rows[0]?.getBoundingClientRect().top
        return { rows: rows.length, fullyVisibleRows: inView.length, rowHeightMin: Math.min(...hs), rowHeightMax: Math.max(...hs), firstRowTop: first ? Math.round(first) : null }
      }, sel)
    }
    out.push(res); console.log(JSON.stringify(res))
    await ctx.close()
  })()
}

await browser.close()
writeJson(path.join(OUT, 'accessibility', 'scenarios.json'), out)
