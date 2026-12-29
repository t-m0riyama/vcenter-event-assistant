// 場面 alert-notify-targets: ルールの通知先と、通知履歴の通知先ごとの結果（Issue #576 の PR E4）。
// 幅 390・800・1366・1920px で、追加のフォーム・ルールの一覧・各ルールの行・通知履歴を撮り、`<テーマ>-layout.json` に
// 計測を書き出す（はみ出し・横スクロール・操作部品の寸法・文字と地のコントラスト）。欄の無い前の版でも動く。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const SIZES = [[390, 844], [800, 900], [1366, 768], [1920, 1080]]
const RULES = {
  default: '通知先が未設定のルール', both: '両方に送るルール', webhook: 'Webhook だけのルール',
  unknown: '設定に無い送り先のルール', none: '通知先が空のルール',
}

const summaryOf = (page, rule) => page.getByLabel(new RegExp(`^${rule}、`)).first()

async function openSettings(page, base) {
  await page.goto(`${base}/#/settings/alerts`)
  await page.reload()
  await page.getByRole('heading', { name: '一覧' }).waitFor()
  await page.waitForTimeout(300)
}

/** 区画の中の操作部品の寸法、右へのはみ出し、通知先と結果の文字のコントラスト。 */
const measure = (target) => target.evaluate((root) => {
  const box = root.getBoundingClientRect()
  const canvas = document.createElement('canvas').getContext('2d', { willReadFrequently: true })
  // 半透明の地は、下の地から順に重ねて色を出す。
  const paint = (colors) => {
    canvas.clearRect(0, 0, 1, 1)
    for (const color of colors) {
      canvas.fillStyle = color
      canvas.fillRect(0, 0, 1, 1)
    }
    return [...canvas.getImageData(0, 0, 1, 1).data].slice(0, 3)
  }
  const luminance = (rgb) => {
    const [r, g, b] = rgb.map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const contrast = (el) => {
    const layers = []
    for (let node = el; node; node = node.parentElement) layers.unshift(getComputedStyle(node).backgroundColor)
    const [a, b] = [paint(layers), paint([...layers, getComputedStyle(el).color])].map(luminance)
    return Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100
  }
  const shown = (selector) => [...root.querySelectorAll(selector)].filter((el) => el.getClientRects().length > 0)
  const texts = '.alert-rule-targets label, .alert-rule-targets legend, .alert-rule-targets p, .alert-rule-targets-badge,'
    + ' .col-status span, .col-status div, .col-status li, .state-badge'
  return {
    pageOverflowX: document.documentElement.scrollWidth - innerWidth,
    height: Math.round(box.height),
    overflowX: root.scrollWidth - root.clientWidth,
    controls: shown('input:not([type=checkbox]), select, .btn, summary, label.check').map((el) => {
      const r = el.getBoundingClientRect()
      return {
        name: (el.getAttribute('aria-label') ?? el.textContent).trim().slice(0, 60),
        width: Math.round(r.width), height: Math.round(r.height), outside: Math.max(Math.round(r.right - box.right), 0),
      }
    }),
    outside: shown('*').filter((el) => el.getBoundingClientRect().right > box.right + 1).length,
    contrast: Object.fromEntries(shown(texts).filter((el) => el.textContent.trim()).map((el) => (
      [`${el.className || el.tagName}: ${el.textContent.trim().slice(0, 24)}`, contrast(el)]
    ))),
  }
})

export async function shots(page, { base, theme, out, save }) {
  const results = {}
  for (const [width, height] of SIZES) {
    await page.setViewportSize({ width, height })
    await openSettings(page, base)
    const form = page.locator('form.alert-rules-add-form')
    await save(`${width}-add-form`, form)
    const found = { add: await measure(form) }
    const list = page.locator('ul.alert-rules-list')
    await save(`${width}-list`, list)
    found.list = await measure(list)
    for (const [key, name] of Object.entries(RULES)) {
      await openSettings(page, base)
      await summaryOf(page, name).click()
      await page.waitForTimeout(300)
      const row = page.locator('li.settings-list__item', { has: summaryOf(page, name) })
      await save(`${width}-row-${key}`, row)
      found[`row-${key}`] = await measure(row)
      const mail = row.getByRole('checkbox', { name: /メール$/ })
      if (key === 'both' && await mail.count()) {
        await mail.uncheck()
        await save(`${width}-row-both-no-mail`, row)
        found['row-both-no-mail'] = await measure(row)
      }
    }
    await page.goto(`${base}/#/alerts`)
    await page.reload()
    const table = page.locator('table.alert-history-table')
    await table.waitFor()
    await page.waitForTimeout(300)
    await save(`${width}-history`)
    found.history = await measure(page.locator('.alert-history-panel .table-container'))
    await table.locator('td.col-status').first().scrollIntoViewIfNeeded()
    await table.evaluate((el) => { el.parentElement.scrollLeft = el.parentElement.scrollWidth })
    await save(`${width}-history-right`, page.locator('.alert-history-panel .table-container'))
    results[width] = found
  }
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
