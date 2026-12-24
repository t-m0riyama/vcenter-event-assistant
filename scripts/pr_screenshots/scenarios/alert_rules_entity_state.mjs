// 場面 alert-rules-entity-state: 設定の「アラート」の、状態と期限のルールの条件と日数・センサーの重さ（Issue #576 の C3・C4）。
// 幅 390・800・1280・1920px で、追加のフォーム・行・一覧を撮り、`<テーマ>-layout.json` に計測を書き出す
// （はみ出し・横スクロール・操作部品の寸法）。欄の無い前の版でも動く。ほかの種類のフォームと行は、前後で比べるために撮る。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const SIZES = [[390, 844], [800, 900], [1280, 800], [1920, 1080]]
const OTHER_TYPES = ['event_score', 'metric_threshold', 'event_pattern']
const OTHER_ROWS = { score: 'スコア', metric: 'CPU 使用率', pattern: 'mock-demo-event-pattern' }
const ALL_CONDITIONS = {
  name: '全部の条件', rule_type: 'entity_state', alert_level: 'warning', is_enabled: false,
  config: {
    conditions: [
      'time_skew', 'ntp_no_servers', 'ntp_not_running', 'mount_inaccessible', 'host_certificate', 'vcenter_certificate', 'license',
    ],
    expiry_days: 60,
  },
}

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
  const controls = [...root.querySelectorAll('input:not([type=checkbox]), select, .btn, summary, label.check')]
    .filter((el) => el.getClientRects().length > 0)
    .map((el) => {
      const r = el.getBoundingClientRect()
      return {
        name: el.getAttribute('aria-label') ?? el.closest('label')?.textContent?.trim().slice(0, 40) ?? el.textContent.trim().slice(0, 40),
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
    const result = {}
    const shoot = async (name, target) => {
      await save(`${width}-${name}`, target)
      result[name] = await measure(target)
    }

    await open(page, base)
    const form = page.locator('form.alert-rules-add-form')
    const type = form.getByLabel('タイプ')
    for (const other of OTHER_TYPES) {
      await type.selectOption(other)
      await shoot(`add-${other}`, form)
    }
    if (await type.locator('option[value=entity_state]').count()) {
      await type.selectOption('entity_state')
      await shoot('add-state', form)
      await form.getByLabel('ルール名').fill('証明書')
      await form.getByRole('button', { name: '追加' }).click()
      await shoot('add-state-error', form)
      await form.getByLabel('ホストの証明書の期限').check()
      await form.getByText('知らせ方の説明').click()
      await shoot('add-state-expiry-help', form)
    }

    await open(page, base)
    const intro = page.locator('.alert-rules-panel > p.hint').first()
    await shoot('intro', intro)
    result.formTop = await form.evaluate((el) => el.getBoundingClientRect().top + scrollY)
    await shoot('list', page.locator('ul.alert-rules-list'))
    for (const [name, rule] of Object.entries(OTHER_ROWS)) await shoot(`row-${name}`, await openRow(page, base, rule))
    await shoot('row-state', await openRow(page, base, '時刻とマウント'))
    await shoot('row-unusable', await openRow(page, base, '使えない値'))
    const row = await openRow(page, base, '証明書とライセンス')
    await shoot('row-expiry', row)
    const license = row.getByLabel('ライセンスの期限')
    if (await license.count()) {
      await license.uncheck()
      await shoot('row-expiry-removing', row)
    }
    // 使えない条件が残るルールで、別の条件を変えて保存する（誤りの印と、フォーカスの位置）。
    const unusable = await openRow(page, base, '使えない値')
    const skew = unusable.getByLabel('ホストの時刻のずれ')
    if (await skew.count()) {
      await skew.check()
      await unusable.getByRole('button', { name: '保存' }).press('Enter')
      await shoot('row-unusable-save', unusable)
    }
    // 条件が 7 つのルール（要約が 2 行で切れるか）と、無効のルールの注意。上の写真の位置を変えないよう、ここで足して消す。
    const headers = { 'X-Requested-With': 'XMLHttpRequest' }
    const created = await page.request.post(`${base}/api/alerts/rules`, { headers, data: ALL_CONDITIONS })
    const all = await openRow(page, base, ALL_CONDITIONS.name)
    await shoot('row-all-conditions', all)
    const mount = all.getByLabel('届かないマウント')
    if (await mount.count()) {
      await mount.uncheck()
      await shoot('row-disabled-removing', all)
    }
    await page.request.delete(`${base}/api/alerts/rules/${(await created.json()).id}`, { headers })
    // センサーの条件（C4）。欄の無い前の版では撮らない。
    await open(page, base)
    await type.selectOption('entity_state')
    if (await form.getByLabel('センサーの異常').count()) {
      await form.getByLabel('センサーの異常').check()
      await form.getByLabel('ホストの証明書の期限').check()
      await shoot('add-state-sensor', form)
      const eight = { ...ALL_CONDITIONS, config: { ...ALL_CONDITIONS.config, sensor_level: 'yellow' } }
      eight.config.conditions = ['time_skew', 'ntp_no_servers', 'ntp_not_running', 'mount_inaccessible', 'sensor', ...ALL_CONDITIONS.config.conditions.slice(4)]
      const added = await page.request.post(`${base}/api/alerts/rules`, { headers, data: eight })
      await shoot('row-sensor-all', await openRow(page, base, eight.name))
      await page.request.delete(`${base}/api/alerts/rules/${(await added.json()).id}`, { headers })
    }
    results[width] = result
  }
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
