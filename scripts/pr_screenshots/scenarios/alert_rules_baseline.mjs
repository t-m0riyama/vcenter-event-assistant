// 場面 alert-rules-baseline: 設定の「アラート」の、平常との比較のルールの行（Issue #576 の D1・D2）。
// 幅 390・800・1280・1920px で、ほかの種類の追加のフォームと行（前後で比べるため）と、平常との比較の行を撮り、
// `<テーマ>-layout.json` に計測を書き出す（はみ出し・横スクロール・操作部品の寸法）。その行や除く種別の欄の無い前の版でも動く。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const SIZES = [[390, 844], [800, 900], [1280, 800], [1920, 1080]]
const TYPES = ['event_score', 'metric_threshold', 'event_pattern', 'entity_state']
const ROWS = { score: 'スコア', metric: 'CPU 使用率', pattern: '切断', state: '証明書' }
const BASELINE_ROWS = { baseline: '平常より多い種別', 'baseline-none': '平常より多い種別（除外なし）', 'baseline-many': '除く種別が 200 件' }
const LONG_TYPE = `com.example.${'x'.repeat(500)}`

const summaryOf = (page, rule) => page.locator(`[aria-label^="${rule}、"]`).first()

async function open(page, base) {
  await page.goto(`${base}/#/settings/alerts`)
  await page.reload()
  await page.getByRole('heading', { name: '一覧' }).waitFor()
}

const measure = (target) => target.evaluate((root) => {
  const box = root.getBoundingClientRect()
  return {
    pageOverflowX: document.documentElement.scrollWidth - innerWidth,
    height: Math.round(box.height),
    overflowX: root.scrollWidth - root.clientWidth,
    controls: [...root.querySelectorAll('input:not([type=checkbox]), select, textarea, .btn, summary, label.check')]
      .filter((el) => el.getClientRects().length > 0)
      .map((el) => {
        const r = el.getBoundingClientRect()
        return {
          name: (el.getAttribute('aria-label') ?? el.closest('label')?.textContent ?? el.textContent).trim().slice(0, 40),
          left: Math.round(r.left), top: Math.round(r.top - box.top), width: Math.round(r.width), height: Math.round(r.height),
          outside: Math.max(Math.round(r.right - box.right), 0),
        }
      }),
  }
})

export async function shots(page, { base, theme, out, save }) {
  const results = {}
  for (const [width, height] of SIZES) {
    await page.setViewportSize({ width, height })
    const result = {}
    const shoot = async (name, target) => {
      await save(`${width}-${name}`, target)
      result[name] = await measure(target)
    }
    await open(page, base)
    const form = page.locator('form.alert-rules-add-form')
    const type = form.getByLabel('タイプ')
    result.options = await type.locator('option').allTextContents()
    for (const value of TYPES) {
      await type.selectOption(value)
      await shoot(`add-${value}`, form)
    }
    if (await type.locator('option[value=baseline_unusual]').count()) {
      await type.selectOption('baseline_unusual')
      await shoot('add-baseline', form)
      const excluded = form.locator('textarea')
      await form.getByLabel('ルール名').fill('いつもより多いイベント')
      await excluded.fill(['vim.event.UserLoginSessionEvent', `${LONG_TYPE}x`].join('\n'))
      await form.getByRole('button', { name: '追加', exact: true }).click()
      await shoot('add-baseline-error', form)
      await excluded.fill('vim.event.UserLoginSessionEvent')
      await form.getByText('知らせ方の説明').click()
      await shoot('add-baseline-help', form)
      await form.getByText('知らせ方の説明').click()
      await form.getByLabel('記録のある種別から探す').fill('vim.event.Left')
      await form.getByRole('button', { name: '追加', exact: true }).click()
      await shoot('add-baseline-candidate-left', form)
    }
    await open(page, base)
    await shoot('intro', page.locator('.alert-rules-panel > p.hint').first())
    result.formTop = await form.evaluate((el) => el.getBoundingClientRect().top + scrollY)
    await shoot('list', page.locator('ul.alert-rules-list'))
    for (const [name, rule] of Object.entries({ ...ROWS, ...BASELINE_ROWS })) {
      await open(page, base)
      const summary = summaryOf(page, rule)
      if (!(await summary.count())) continue
      await summary.click()
      await page.waitForTimeout(300)
      const row = page.locator('li.settings-list__item', { has: summary })
      await shoot(`row-${name}`, row)
      const excluded = row.locator('textarea')
      if (!(await excluded.count())) continue
      if (name === 'baseline') {
        await excluded.fill(`${await excluded.inputValue()}\n${LONG_TYPE}`)
        await shoot('row-baseline-adding', row)
        await row.getByLabel(/記録のある種別から探す/).fill('vim.event.Left')
        await row.getByRole('button', { name: '保存' }).press('Enter')
        await shoot('row-baseline-candidate-left', row)
        // 画面の知らない設定が残ったルールの 422（応答を差し替える）。理由は上の帯に出る。
        await page.route('**/api/alerts/rules/*', (route) => route.fulfill({
          status: 422, json: { detail: 'baseline_unusual config does not accept: weeks' },
        }))
        await row.getByLabel(/記録のある種別から探す/).fill('')
        await row.getByRole('button', { name: '保存' }).press('Enter')
        const banner = page.getByRole('alert').filter({ hasText: 'weeks' })
        await banner.waitFor()
        await page.unroute('**/api/alerts/rules/*')
        await banner.scrollIntoViewIfNeeded()
        await save(`${width}-banner-unknown-setting`, page)
        await shoot('banner', banner)
      }
      if (name === 'baseline-many') {
        await row.getByLabel(/記録のある種別から探す/).fill('vim.event.One.More')
        await row.getByRole('button', { name: /加える/ }).click()
        await shoot('row-baseline-too-many', row)
      }
    }
    results[width] = result
  }
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
