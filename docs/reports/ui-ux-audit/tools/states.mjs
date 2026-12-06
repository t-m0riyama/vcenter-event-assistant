// 状態の確認：読み込み中・処理失敗・入力エラー・処理成功・誤操作防止・回復性・キーボード
// すべてメモリ DB の監査用サーバー（:9411）に対して行う。
import path from 'node:path'
import { OUT, SEED, USER, ensureDir, writeJson, launch, login, newCtx, openMainTab, openSettingsTab, settle, VIEWPORTS } from './common.mjs'

const dir = ensureDir(path.join(OUT, 'screenshots', 'states'))
const vp = VIEWPORTS.find((v) => v.name === '1440')
const log = []
const browser = await launch()
const state = await login(browser, SEED)

async function step(id, title, fn) {
  const ctx = await newCtx(browser, { state, viewport: vp })
  const page = await ctx.newPage()
  const dialogs = []
  page.on('dialog', async (d) => { dialogs.push({ type: d.type(), message: d.message() }); await d.dismiss() })
  const rec = { id, title, ok: true, notes: [], shots: [], dialogs }
  const shot = async (name, opts = {}) => { const p = path.join(dir, `${id}_${name}.png`); await page.screenshot({ path: p, ...opts }); rec.shots.push(path.relative(OUT, p)) }
  try { await fn({ page, ctx, shot, note: (n) => rec.notes.push(n) }) } catch (e) { rec.ok = false; rec.error = String(e).slice(0, 400); try { await shot('error') } catch {} }
  log.push(rec); console.log(id, rec.ok ? 'ok' : 'NG ' + rec.error, rec.notes.join(' | ').slice(0, 400))
  await ctx.close()
}
const alerts = async (page) => page.locator('[role="alert"]:visible, [role="status"]:visible').allInnerTexts()

// --- 読み込み中 ---
await step('S01-loading-events', 'イベント一覧の読み込み中', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await page.route('**/api/events**', async (r) => { await new Promise((res) => setTimeout(res, 4000)); await r.continue() })
  await openMainTab(page, 'イベント')
  await page.waitForTimeout(800)
  await shot('during')
  note('読み込み中の表示: ' + JSON.stringify(await page.locator('[aria-busy="true"], .loading, [role="progressbar"]').count()) + ' 要素（aria-busy/role=progressbar/.loading）')
  note('表示中の文言: ' + (await page.locator('.panel:visible').first().innerText()).slice(0, 200).replace(/\n/g, ' / '))
})
await step('S02-loading-initial', '初回表示の読み込み中', async ({ page, shot, note }) => {
  await page.route('**/api/**', async (r) => { await new Promise((res) => setTimeout(res, 3000)); await r.continue() })
  await page.goto(SEED + '/'); await page.waitForTimeout(1200)
  await shot('during')
  note('body 文言: ' + (await page.locator('body').innerText()).slice(0, 200).replace(/\n/g, ' / '))
})

// --- 処理失敗 ---
await step('S03-error-500-events', 'イベント一覧が HTTP 500', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await page.route('**/api/events**', (r) => r.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'Internal Server Error' }) }))
  await openMainTab(page, 'イベント'); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('再試行ボタン: ' + await page.getByRole('button', { name: /再試行|もう一度|再読み込み|更新/ }).count())
  await page.unroute('**/api/events**')
  // 回復：タブを切り替えて戻る
  await openMainTab(page, '概要'); await settle(page); await openMainTab(page, 'イベント'); await settle(page)
  await shot('recover-tab-switch')
  note('タブを往復した後の alert: ' + JSON.stringify(await alerts(page)))
})
await step('S04-error-network', 'ネットワーク切断（API が abort）', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await page.route('**/api/**', (r) => r.abort('internetdisconnected'))
  await openMainTab(page, 'ログ'); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
})
await step('S05-error-500-save', 'vCenter の追加が HTTP 500', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  await page.route('**/api/vcenters', (r) => r.request().method() === 'POST' ? r.fulfill({ status: 500, body: '{"detail":"Internal Server Error"}', contentType: 'application/json' }) : r.continue())
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('表示名').fill('audit-demo-vc'); await panel.getByLabel('ホスト').fill('audit.invalid'); await panel.getByLabel('ユーザー').fill('demo'); await panel.getByLabel('パスワード').fill('demo')
  await panel.getByRole('button', { name: '追加', exact: true }).click(); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('入力値が残っているか（表示名）: ' + await panel.getByLabel('表示名').inputValue())
  const banner = page.locator('[role="alert"]').first()
  if (await banner.count()) { const b = await banner.boundingBox(); note('エラーバナーの位置 y=' + Math.round(b.y) + '（ビューポート高 ' + vp.height + '）') }
})

// --- 入力エラー ---
await step('S06-input-vcenter-empty', 'vCenter を空のまま追加', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByRole('button', { name: '追加', exact: true }).click(); await page.waitForTimeout(800)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('aria-invalid の数: ' + await page.locator('[aria-invalid="true"]:visible').count())
  note('validationMessage: ' + JSON.stringify(await panel.locator('input:invalid').evaluateAll((els) => els.map((e) => `${e.name || e.id}:${e.validationMessage}`))))
})
await step('S07-input-vcenter-port', 'vCenter のポートに範囲外の値', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('表示名').fill('audit-port'); await panel.getByLabel('ホスト').fill('audit.invalid'); await panel.getByLabel('ポート').fill('99999'); await panel.getByLabel('ユーザー').fill('demo'); await panel.getByLabel('パスワード').fill('demo')
  await panel.getByRole('button', { name: '追加', exact: true }).click(); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('aria-invalid の数: ' + await page.locator('[aria-invalid="true"]:visible').count())
})
await step('S08-input-alert-rule-empty', 'アラートルールを名前なしで追加', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'アラート'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('閾値').first().fill('')
  const add = panel.getByRole('button', { name: '追加', exact: true }).first()
  note('追加ボタンの disabled: ' + await add.isDisabled())
  if (!(await add.isDisabled())) await add.click()
  await page.waitForTimeout(800)
  await add.scrollIntoViewIfNeeded(); await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('aria-invalid の数: ' + await page.locator('[aria-invalid="true"]:visible').count())
})
await step('S09-input-user-mismatch', 'ユーザー作成でパスワード不一致', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'ユーザー'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('ユーザー名').fill('audit-user'); await panel.getByLabel('初期パスワード', { exact: true }).fill('abcdefgh12345'); await panel.getByLabel('初期パスワード（確認）').fill('different-pass')
  await panel.getByRole('button', { name: '作成', exact: true }).click(); await page.waitForTimeout(800)
  await shot('after', { fullPage: true })
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('aria-invalid の数: ' + await page.locator('[aria-invalid="true"]:visible').count())
})
await step('S10-input-login-wrong', 'ログインでパスワード誤り', async ({ ctx, page, shot, note }) => {
  await ctx.clearCookies()
  await page.goto(SEED + '/'); await page.getByLabel('ユーザー名').waitFor()
  await page.getByLabel('ユーザー名').fill(USER); await page.getByLabel('パスワード').fill('wrong-password')
  await page.getByRole('button', { name: 'ログイン' }).click(); await page.waitForTimeout(1200)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('パスワード欄の値が残るか: ' + ((await page.getByLabel('パスワード').inputValue()).length > 0))
  note('フォーカス先: ' + await page.evaluate(() => document.activeElement?.getAttribute('aria-label') || document.activeElement?.id || document.activeElement?.tagName))
})

// --- 処理成功 ---
await step('S11-success-vcenter-add', 'vCenter を追加（成功）', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByLabel('表示名').fill('audit-demo-vc'); await panel.getByLabel('ホスト').fill('audit-demo.invalid'); await panel.getByLabel('ユーザー').fill('demo'); await panel.getByLabel('パスワード').fill('demo-password')
  await panel.getByRole('button', { name: '追加', exact: true }).click(); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
  note('一覧に追加: ' + await panel.getByText('audit-demo-vc').count())
  note('入力欄がクリアされたか（表示名）: ' + JSON.stringify(await panel.getByLabel('表示名').inputValue()))
})
await step('S12-success-connection-test', 'vCenter の接続テスト（モック）', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByRole('button', { name: '接続テスト' }).first().click(); await settle(page, 1500)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
})
await step('S13-success-memo', 'イベントの運用メモを保存', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, 'イベント'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByRole('button', { name: '編集' }).first().click(); await page.waitForTimeout(500)
  await shot('editing')
  const ta = page.locator('textarea:visible').first()
  await ta.fill('監査用のメモ（メモリ DB）')
  await page.getByRole('button', { name: '保存' }).first().click(); await settle(page)
  await shot('after')
  note('alert/status: ' + JSON.stringify(await alerts(page)))
})

// --- 誤操作防止 ---
await step('S14-confirm-delete-vcenter', 'vCenter の削除の確認', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  await panel.getByRole('button', { name: '削除' }).first().click(); await page.waitForTimeout(800)
  await shot('after')
  note('modal dialog: ' + await page.locator('[role="dialog"]:visible, dialog[open]').count())
})
await step('S15-confirm-disable-vcenter', 'vCenter の無効化の確認', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'vCenter'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  const btn = panel.getByRole('button', { name: '無効', exact: true }).first()
  note('無効ボタンの aria-label/title: ' + JSON.stringify([await btn.getAttribute('aria-label'), await btn.getAttribute('title')]))
  await btn.click(); await settle(page)
  await shot('after')
  note('modal dialog: ' + await page.locator('[role="dialog"]:visible, dialog[open]').count())
  note('alert/status: ' + JSON.stringify(await alerts(page)))
})
await step('S16-confirm-delete-alert-rule', 'アラートルールの削除の確認', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, '設定'); await openSettingsTab(page, 'アラート'); await settle(page)
  const panel = page.locator('.panel:visible').first()
  const del = panel.getByRole('button', { name: /削除/ })
  note('削除系ボタン: ' + JSON.stringify(await del.allInnerTexts()))
  const target = panel.getByRole('button', { name: '削除', exact: true }).first()
  if (await target.count()) { await target.click(); await page.waitForTimeout(800) }
  await shot('after')
  note('modal dialog: ' + await page.locator('[role="dialog"]:visible, dialog[open]').count())
})

// --- 回復性：セッション切れ ---
await step('S17-session-expired', '操作中にセッションが切れる', async ({ ctx, page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, 'イベント'); await settle(page)
  await ctx.clearCookies()
  await openMainTab(page, '通知履歴'); await settle(page)
  await page.locator('.panel:visible').first().getByRole('button', { name: '一覧を更新' }).click().catch(() => {})
  await settle(page)
  await shot('after')
  note('ログイン画面に戻った: ' + await page.getByLabel('ユーザー名').count())
  note('alert/status: ' + JSON.stringify(await alerts(page)))
})

// --- キーボード：フォーカスの見え方 ---
await step('S18-keyboard-focus', 'Tab キーでの移動とフォーカスの見え方', async ({ page, shot, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await openMainTab(page, 'イベント'); await settle(page)
  await page.evaluate(() => { document.activeElement?.blur(); window.scrollTo(0, 0) })
  const seq = []
  for (let i = 0; i < 30; i++) {
    await page.keyboard.press('Tab')
    const info = await page.evaluate(() => {
      const el = document.activeElement; if (!el) return null
      const s = getComputedStyle(el); const r = el.getBoundingClientRect()
      const ring = (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || (s.boxShadow && s.boxShadow !== 'none')
      return { tag: el.tagName.toLowerCase(), cls: (el.className || '').toString().slice(0, 60), name: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40), ring, outline: s.outlineStyle + ' ' + s.outlineWidth, shadow: s.boxShadow.slice(0, 60), inView: r.top >= 0 && r.bottom <= innerHeight }
    })
    seq.push(info)
    if (i === 3 || i === 12 || i === 20) await shot('tab' + (i + 1))
  }
  note('リングなし: ' + JSON.stringify(seq.filter((x) => x && !x.ring)))
  writeJson(path.join(OUT, 'accessibility', 'keyboard-events-tab-sequence.json'), seq)
})
await step('S19-skip-link', 'スキップリンク・ランドマーク', async ({ page, note }) => {
  await page.goto(SEED + '/'); await settle(page)
  await page.keyboard.press('Tab')
  note('最初の Tab の行き先: ' + await page.evaluate(() => (document.activeElement?.getAttribute('aria-label') || document.activeElement?.textContent || '').trim().slice(0, 40)))
  note('main 要素: ' + await page.locator('main').count() + ' / h1: ' + await page.locator('h1').count() + ' / skip link: ' + await page.locator('a[href^="#main"], .skip-link').count())
  note('html lang: ' + await page.getAttribute('html', 'lang'))
  note('document.title: ' + await page.title())
  await openMainTab(page, 'イベント'); await settle(page)
  note('イベントタブで document.title: ' + await page.title())
})

await browser.close()
writeJson(path.join(OUT, 'accessibility', 'states.json'), log)
