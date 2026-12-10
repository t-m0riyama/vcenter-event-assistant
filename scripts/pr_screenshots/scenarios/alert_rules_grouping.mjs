// 場面 alert-rules-grouping: 設定の「アラート」の、障害パターンのルールの通知のまとめ方（Issue #573）。
// 写真は 1280px（追加のフォームと、展開して編集中の行）。計測は 1440・1280・1024・768px（高さ 900）と
// 1366×768 で行い、`<テーマ>-layout.json` に書き出す（行の高さ・ボタンの寸法・はみ出し・横スクロール・
// 保存が画面の中に見えるか・見えないときに要るスクロールの量）。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const SIZES = [[1440, 900], [1280, 900], [1024, 900], [768, 900], [1366, 768]]
const RULE = 'ストレージの障害'

const row = (page) => page.locator('li', { has: page.getByLabel(new RegExp(`^${RULE}、`)) }).first()

function measure(page, width, height) {
  return page.evaluate(({ width, height, rule }) => {
    const summary = [...document.querySelectorAll('[aria-label]')]
      .find((el) => el.getAttribute('aria-label').startsWith(`${rule}、`))
    const li = summary.closest('li')
    const rect = (el) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return {
        left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom),
        width: Math.round(r.width), height: Math.round(r.height),
      }
    }
    const buttons = [...li.querySelectorAll('.btn')].map((el) => ({
      text: el.textContent.trim(),
      ...rect(el),
      labelOverflow: el.scrollWidth - el.clientWidth,
      // 画面の中に見えるか（左右と、上下とも。下に隠れていれば、見えるまでに要るスクロールも出す）。
      visible: el.getBoundingClientRect().right <= innerWidth && el.getBoundingClientRect().bottom > 0
        && el.getBoundingClientRect().top < innerHeight && el.getBoundingClientRect().bottom <= innerHeight,
      scrollToSee: Math.max(Math.round(el.getBoundingClientRect().bottom - innerHeight), 0),
    }))
    const grouping = li.querySelector('.alert-rule-grouping select')
    const fields = li.querySelector('.settings-row__fields')
    return {
      width,
      height,
      scrollY: Math.round(scrollY),
      rowTop: Math.round(li.getBoundingClientRect().top),
      pageOverflowX: document.documentElement.scrollWidth - innerWidth,
      rowHeight: Math.round(li.getBoundingClientRect().height),
      fieldsOverflowX: fields ? fields.scrollWidth - fields.clientWidth : null,
      groupingSelect: rect(grouping),
      groupingOutsideRow: grouping ? Math.max(grouping.getBoundingClientRect().right - li.getBoundingClientRect().right, 0) : null,
      buttons,
    }
  }, { width, height, rule: RULE })
}

async function openRule(page, base) {
  await page.goto(`${base}/#/settings/alerts`)
  // 同じ URL では読み直さず、開いた行をもう一度押して閉じてしまうので、毎回読み直す。
  await page.reload()
  await page.getByRole('heading', { name: '一覧' }).waitFor()
  const summary = page.getByLabel(new RegExp(`^${RULE}、`)).first()
  await summary.click()
  await page.waitForTimeout(400)
  return summary
}

export async function shots(page, { base, theme, out, save }) {
  await page.goto(`${base}/#/settings/alerts`)
  await page.getByRole('heading', { name: '追加' }).waitFor()
  await page.getByLabel('タイプ').selectOption('event_pattern')
  await page.waitForTimeout(400)
  await save('add-form', page.locator('form.alert-rules-add-form'))

  await openRule(page, base)
  const grouping = page.getByLabel(`${RULE} の通知のまとめ方`)
  if (await grouping.count()) await grouping.selectOption('shared')
  await page.waitForTimeout(300)
  await row(page).scrollIntoViewIfNeeded()
  await save('editing-row', row(page))
  await save('list', page.locator('ul.alert-rules-list'))

  const results = []
  for (const [width, height] of SIZES) {
    await page.setViewportSize({ width, height })
    await openRule(page, base)
    results.push(await measure(page, width, height))
  }
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
