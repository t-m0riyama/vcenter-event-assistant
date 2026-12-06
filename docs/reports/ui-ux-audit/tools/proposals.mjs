import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
const dir = path.join(process.env.AUDIT_OUT ?? path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'), 'proposals')
const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1400, height: 360 } })
for (const f of fs.readdirSync(dir).filter((f) => f.endsWith('.html'))) {
  await p.goto('file://' + dir + '/' + f); await p.waitForTimeout(300)
  const ok = await p.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--color-primary-dark').trim())
  await p.screenshot({ path: dir + '/' + f.replace('.html', '.png'), fullPage: true })
  console.log(f, 'token --color-primary-dark =', ok)
}
await b.close()
