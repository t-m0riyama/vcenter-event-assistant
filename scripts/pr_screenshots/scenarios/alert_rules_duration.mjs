// 場面 alert-rules-duration: 設定の「アラート」の、メトリクスのルールの続いた時間の条件（Issue #576 の A2）。
// 幅 390・800・1366・1920px で、追加のフォーム・編集中の行・使えない値の行・一覧を撮り、
// `<テーマ>-layout.json` に計測を書き出す（はみ出し・横スクロール・操作部品の高さ）。欄の無い前の版でも動く。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const SIZES = [[390, 844], [800, 900], [1366, 768], [1920, 1080]]

const summaryOf = (page, rule) => page.getByLabel(new RegExp(`^${rule}、`)).first()
const rowOf = (page, rule) => page.locator('li.settings-list__item', { has: summaryOf(page, rule) })

async function open(page, base) {
  await page.goto(`${base}/#/settings/alerts`)
  await page.reload()
  await page.getByRole('heading', { name: '一覧' }).waitFor()
}

/** 区画の中の操作部品の寸法と、右へのはみ出し。 */
const measure = (target) => target.evaluate((root) => {
  const box = root.getBoundingClientRect()
  const controls = [...root.querySelectorAll('input:not([type=checkbox]), select, .btn, summary')]
    .filter((el) => el.getClientRects().length > 0)
    .map((el) => {
      const r = el.getBoundingClientRect()
      return {
        name: el.getAttribute('aria-label') ?? el.closest('label')?.firstChild?.textContent?.trim() ?? el.textContent.trim(),
        left: Math.round(r.left), top: Math.round(r.top + scrollY), width: Math.round(r.width), height: Math.round(r.height),
        outside: Math.max(Math.round(r.right - box.right), 0),
      }
    })
  return {
    pageOverflowX: document.documentElement.scrollWidth - innerWidth,
    height: Math.round(box.height),
    overflowX: root.scrollWidth - root.clientWidth,
    controls,
  }
})

export async function shots(page, { base, theme, out, save }) {
  const results = {}
  for (const [width, height] of SIZES) {
    await page.setViewportSize({ width, height })
    await open(page, base)
    await page.getByLabel('タイプ').selectOption('metric_threshold')
    const form = page.locator('form.alert-rules-add-form')
    const forMinutes = form.getByLabel('発火までの時間（分）')
    if (await forMinutes.count()) {
      await forMinutes.fill('1.5')
      await form.getByLabel('ルール名').fill('テスト')
      await form.getByRole('button', { name: '追加' }).click()
    }
    await save(`${width}-add-form`, form)
    const add = await measure(form)

    await open(page, base)
    await save(`${width}-list`, page.locator('ul.alert-rules-list'))
    await summaryOf(page, 'CPU 使用率').click()
    await page.waitForTimeout(300)
    await save(`${width}-editing-row`, rowOf(page, 'CPU 使用率'))
    const edit = await measure(rowOf(page, 'CPU 使用率'))
    const more = rowOf(page, 'CPU 使用率').getByText('続いた時間の測り方')
    if (await more.count()) {
      await more.click()
      await save(`${width}-editing-row-help`, rowOf(page, 'CPU 使用率'))
    }

    await open(page, base)
    await summaryOf(page, '前の版の値').click()
    await page.waitForTimeout(300)
    await save(`${width}-unusable-row`, rowOf(page, '前の版の値'))
    results[width] = { add, edit, unusable: await measure(rowOf(page, '前の版の値')) }
  }
  // 追加の送信中（追加の要求に答えないまま撮る。ページはこの後すぐ閉じる）。
  await page.setViewportSize({ width: 1366, height: 768 })
  await open(page, base)
  await page.route('**/api/alerts/rules', (route) => (route.request().method() === 'POST' ? undefined : route.continue()))
  const form = page.locator('form.alert-rules-add-form')
  await form.getByLabel('ルール名').fill('テスト')
  await form.getByRole('button', { name: '追加' }).click()
  await page.waitForTimeout(300)
  await save('1366-adding', form)
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
