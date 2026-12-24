// 場面 alert-rules-key-by: 設定の「アラート」の、イベントスコアのルールのアラートの分け方（Issue #576 の B3）。
// 幅 390・800・1366・1920px で、追加のフォーム・種別ごとの行・対象ごとの行・切り替えた行・一覧を撮り、
// `<テーマ>-layout.json` に計測を書き出す（はみ出し・横スクロール・操作部品の寸法）。欄の無い前の版でも動く。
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

async function openRow(page, base, rule) {
  await open(page, base)
  await summaryOf(page, rule).click()
  await page.waitForTimeout(300)
  return rowOf(page, rule)
}

/** 区画の中の操作部品の寸法と、右へのはみ出し。`top` は区画の上端から。 */
const measure = (target) => target.evaluate((root) => {
  const box = root.getBoundingClientRect()
  const controls = [...root.querySelectorAll('input:not([type=checkbox]), select, .btn, summary')]
    .filter((el) => el.getClientRects().length > 0)
    .map((el) => {
      const r = el.getBoundingClientRect()
      return {
        name: el.getAttribute('aria-label') ?? el.closest('label')?.firstChild?.textContent?.trim() ?? el.textContent.trim(),
        left: Math.round(r.left), top: Math.round(r.top - box.top), width: Math.round(r.width), height: Math.round(r.height),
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
    const form = page.locator('form.alert-rules-add-form')
    await save(`${width}-add-form`, form)
    const add = await measure(form)
    const newKeyBy = form.getByLabel('アラートの分け方')
    let addEntity
    let addEntityHelp
    if (await newKeyBy.count()) {
      await newKeyBy.selectOption('entity')
      await save(`${width}-add-form-entity`, form)
      addEntity = await measure(form)
      await form.getByText('分け方の説明').click()
      await save(`${width}-add-form-entity-help`, form)
      addEntityHelp = await measure(form)
    }

    // 障害パターンの「通知のまとめ方」の欄（見た目が変わらないことを比べる）。
    await form.getByLabel('タイプ').selectOption('event_pattern')
    await form.getByText('まとめ方の説明').click()
    await save(`${width}-add-form-pattern`, form)
    const addPattern = await measure(form)

    await open(page, base)
    await save(`${width}-list`, page.locator('ul.alert-rules-list'))
    const list = await measure(page.locator('ul.alert-rules-list'))

    let row = await openRow(page, base, '種別ごとのルール')
    await save(`${width}-event-type-row`, row)
    const eventType = await measure(row)
    const keyBy = row.getByLabel('種別ごとのルール のアラートの分け方')
    let switched
    if (await keyBy.count()) {
      await keyBy.selectOption('entity')
      await row.getByText('分け方の説明').click()
      await save(`${width}-switched-row-help`, row)
      switched = await measure(row)
    }

    row = await openRow(page, base, '対象ごとのルール')
    await save(`${width}-entity-row`, row)
    const entity = await measure(row)
    row = await openRow(page, base, '前の版の値')
    await save(`${width}-unusable-row`, row)
    row = await openRow(page, base, 'mock-demo-event-pattern')
    await save(`${width}-pattern-row`, row)
    const pattern = await measure(row)
    row = await openRow(page, base, 'CPU 使用率')
    results[width] = { add, addEntity, addEntityHelp, addPattern, pattern, list, eventType, switched, entity, metric: await measure(row) }
  }
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
