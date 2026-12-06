// run.py から呼ばれ、場面（scenarios/<名前>.mjs）の shots を明暗の両テーマで実行する。
// 使い方: node shoot.mjs <base URL> <出力ディレクトリ> <場面>
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const require = createRequire(path.join(here, '..', '..', 'frontend', 'package.json'))
const { chromium } = require('@playwright/test')

const [, , base, out, scenario] = process.argv
const { shots } = await import(pathToFileURL(path.join(here, 'scenarios', `${scenario.replaceAll('-', '_')}.mjs`)).href)

const browser = await chromium.launch()
try {
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
    await context.addInitScript((value) => localStorage.setItem('vea.theme', value), theme)
    const page = await context.newPage()
    await page.goto(`${base}/`)
    await page.getByLabel('ユーザー名').fill(process.env.VEA_DEMO_USERNAME)
    await page.getByLabel('パスワード').fill(process.env.VEA_DEMO_PASSWORD)
    await page.getByRole('button', { name: 'ログイン' }).click()
    await page.getByRole('button', { name: /アカウントメニュー/ }).waitFor()
    await shots(page, {
      base,
      theme,
      /** 出力のディレクトリ（写真のほかに計測の結果などを書き出す場面のため） */
      out,
      /**
       * `<テーマ>-<名前>.png` を書き出す。target を省くとページ全体、要素を渡すとその要素だけ、
       * `page` を渡すと見えている範囲を撮る。要素だけを撮ると、固定の操作バー（タイムラインの
       * タブと調査の見出し）が要素の上に重なり、要素の外へ重ねて出す欄（印の説明など）は写らない。
       * そのときは要素を `scrollIntoView` で画面に入れてから `page` を渡す。
       */
      save: (name, target) =>
        (target ?? page).screenshot({ path: path.join(out, `${theme}-${name}.png`), ...(target ? {} : { fullPage: true }) }),
    })
    await context.close()
  }
} finally {
  await browser.close()
}
