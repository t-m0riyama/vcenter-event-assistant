// 場面 button-variants: 修飾の付いたボタンの見た目と、はみ出し・折り返し・横スクロールの計測。
// 写真は 1280px。計測は 1440・1024・768・390px で行い、`<テーマ>-layout.json` に書き出す。
import { writeFileSync } from 'node:fs'
import path from 'node:path'

const WIDTHS = [1440, 1024, 768, 390]
const INCIDENT = 'デモ: 診断コマンドで NIC を調査'

/** 見えている .btn ごとに、ラベルのはみ出し・高さ・入れ物からのはみ出しと、ページの横スクロールを測る */
function measure(page, label) {
  return page.evaluate((label) => {
    const buttons = [...document.querySelectorAll('.btn')].filter((el) => el.getClientRects().length > 0)
    return {
      label,
      width: innerWidth,
      pageOverflowX: document.documentElement.scrollWidth - innerWidth,
      // 画面の右端を越える要素のうち、いちばん外側のもの（横スクロールの原因を探すため）
      overflowing: [...document.querySelectorAll('body *')]
        .filter((el) => el.getClientRects().length > 0 && el.getBoundingClientRect().right > innerWidth + 1)
        .filter((el) => {
          // 横にスクロールする入れ物の中の要素は、ページの横スクロールの原因ではない
          for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
            if (['auto', 'scroll', 'hidden', 'clip'].includes(getComputedStyle(p).overflowX)) return false
          }
          return true
        })
        .sort((x, y) => y.getBoundingClientRect().right - x.getBoundingClientRect().right)
        .slice(0, 5)
        .map((el) => `${el.tagName.toLowerCase()}.${[...el.classList].join('.')} right=${Math.round(el.getBoundingClientRect().right)} "${el.textContent.trim().slice(0, 20)}"`),
      buttons: buttons.map((el) => {
        const rect = el.getBoundingClientRect()
        const box = el.closest('td, dialog, footer, section, li, form') ?? document.body
        const outer = box.getBoundingClientRect()
        return {
          text: el.textContent.trim().slice(0, 30),
          className: el.className,
          width: Math.round(rect.width),
          height: Math.round(rect.height),
          labelOverflow: el.scrollWidth - el.clientWidth,
          outsideBox: Math.round(Math.max(rect.right - outer.right, outer.left - rect.left, 0)),
        }
      }),
    }
  }, label)
}

async function openEvents(page, base) {
  await page.goto(`${base}/#/events`)
  await page.locator('td.event-comment-cell:not(.event-comment-cell--readonly)').first().waitFor()
  await page.waitForTimeout(500)
}

/** インシデントのタブは詳細の表示を保つので、詳細が開いていたら一覧に戻す */
async function openIncidentList(page, base) {
  await page.goto(`${base}/#/incidents`)
  const back = page.getByRole('button', { name: '一覧に戻る' })
  await page.getByRole('button', { name: /^(検索|一覧に戻る)$/ }).first().waitFor()
  if (await back.isVisible()) await back.click()
  await page.getByRole('button', { name: '検索' }).waitFor()
}

async function openIncident(page, base) {
  await openIncidentList(page, base)
  // 概要の「対処が必要なもの」（Issue #542）にも同じ名前のリンクが出る。概要は隠れたまま残るので、表示中のものに絞る
  await page.getByText(INCIDENT).filter({ visible: true }).first().click()
  await page.getByRole('heading', { name: '対応手順', level: 3 }).waitFor()
  await page.waitForTimeout(800)
}

async function openPasswordDialog(page) {
  await page.getByRole('button', { name: /アカウントメニュー/ }).click()
  await page.getByRole('menuitem', { name: 'パスワード変更' }).click()
  await page.getByRole('dialog').waitFor()
  await page.waitForTimeout(300)
}

export async function shots(page, { base, theme, out, save }) {
  const results = []

  // 写真（1280px）
  await openEvents(page, base)
  const cell = page.locator('td.event-comment-cell:not(.event-comment-cell--readonly)').first()
  const row = cell.locator('xpath=..')
  await save('events-memo', row)
  await row.hover()
  await save('events-memo-hover', row)
  await cell.getByRole('button', { name: '編集' }).click()
  await save('events-memo-editing', row)
  await cell.getByRole('button', { name: 'キャンセル' }).click()
  await page.locator('.toolbar__pagination--bottom').scrollIntoViewIfNeeded()
  await save('events-page', page)

  await page.getByRole('button', { name: 'インシデントに追加' }).first().click()
  await page.getByRole('dialog').waitFor()
  await page.waitForTimeout(300)
  await save('incident-link-dialog', page.getByRole('dialog'))
  await page.keyboard.press('Escape')

  await openIncident(page, base)
  await save('incident-detail')

  await openPasswordDialog(page)
  await save('password-dialog', page.getByRole('dialog'))
  await page.keyboard.press('Escape')

  // 計測（幅ごと）
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 })
    await openEvents(page, base)
    results.push(await measure(page, 'events'))
    await page.locator('td.event-comment-cell:not(.event-comment-cell--readonly)').first().getByRole('button', { name: '編集' }).click()
    results.push(await measure(page, 'events-editing'))
    if (width === 390) await save('events-memo-390', page.locator('td.event-comment-cell:not(.event-comment-cell--readonly)').first())
    await page.locator('td.event-comment-cell:not(.event-comment-cell--readonly)').first().getByRole('button', { name: 'キャンセル' }).click()
    await openIncidentList(page, base)
    results.push(await measure(page, 'incidents'))
    await openIncident(page, base)
    results.push(await measure(page, 'incident-detail'))
    await openPasswordDialog(page)
    results.push(await measure(page, 'password-dialog'))
    if (width === 390) await save('password-dialog-390', page.getByRole('dialog'))
    await page.keyboard.press('Escape')
  }
  await page.setViewportSize({ width: 1280, height: 900 })
  writeFileSync(path.join(out, `${theme}-layout.json`), JSON.stringify(results, null, 2))
}
