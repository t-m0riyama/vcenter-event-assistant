// UX-010: タブ行の幅の上限を外したとき（.app の max-width を none）に収まるタブの数。ソースは変えず、スタイルを注入して計測する
import path from 'node:path'
import { OUT, SEED, launch, login, newCtx, settle, writeJson } from './common.mjs'
const browser = await launch()
const state = await login(browser, SEED)
const res = []
for (const [w, h] of [[1920, 1080], [1440, 900], [1366, 768]]) {
  for (const mode of ['current', 'no-max-width']) {
    const ctx = await newCtx(browser, { state, viewport: { name: String(w), width: w, height: h } })
    const page = await ctx.newPage()
    await page.goto(SEED + '/'); await settle(page)
    if (mode === 'no-max-width') { await page.addStyleTag({ content: '.app{max-width:none}' }); await page.waitForTimeout(500) }
    const r = await page.evaluate(() => {
      const nav = document.querySelector('nav[aria-label="メインタブ"]')
      const tabs = [...nav.querySelectorAll('.tabs__track > button')]
      const track = nav.querySelector('.tabs__track').getBoundingClientRect()
      const gap = parseFloat(getComputedStyle(nav.querySelector('.tabs__track')).columnGap) || 0
      const need = tabs.reduce((s, b) => s + b.scrollWidth, 0) + gap * (tabs.length - 1)
      return { trackWidth: Math.round(track.width), widthNeededForAllTabs: Math.round(need), visible: tabs.filter((b) => !b.dataset.overflowed).map((b) => b.textContent.trim()), hidden: tabs.filter((b) => b.dataset.overflowed).map((b) => b.textContent.trim()), triggerVisible: !!nav.querySelector('.tabs__trigger')?.getBoundingClientRect().width }
    })
    const shot = path.join(OUT, 'screenshots', 'states', `UX-010-tabs_${w}_${mode}.png`)
    await page.screenshot({ path: shot, clip: { x: 0, y: 0, width: w, height: Math.ceil(await page.evaluate(() => document.querySelector("nav[aria-label=\"メインタブ\"]").getBoundingClientRect().bottom + 16)) } })
    res.push({ viewport: `${w}x${h}`, mode, ...r, screenshot: path.relative(OUT, shot) })
    console.log(w, mode, r.trackWidth, r.widthNeededForAllTabs, 'visible', r.visible.length, 'hidden', r.hidden.join(','), 'trigger', r.triggerVisible)
    await ctx.close()
  }
}
await browser.close()
writeJson(path.join(OUT, 'accessibility', 'measure-ux010-tabs.json'), res)
