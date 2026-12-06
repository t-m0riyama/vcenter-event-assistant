import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

/**
 * 操作部品の高さは 44px 以上（docs/design/design-ui-ux.md 1.1）。
 * 専用のクラスで `.btn` などを上書きして min-height を下げる漏れを、CSS の宣言から拾う。
 *
 * - タイムライン（panels/timeline/）は 1.1 で対象外としたので見ない。
 * - 高さを余白だけで決める部品（summary など）は拾えない。そこはブラウザでの計測で補う。
 * - 前提: 1 つの規則を `セレクタ { 宣言 }` で書く（@media などの入れ子の中も、内側の規則として拾う）。
 */
const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..')

const MIN_PX = 44

/** セレクタの最後の部分（疑似要素を除く）が押せる部品を指すか */
const INTERACTIVE = /(^|[\s>+~(,])(button|summary)\b|\.btn(?![\w-])|role=['"]?tab\b|__menu-item\b|__close-btn\b|-button\b|__item\b/

/** 理由があって 44px 未満を許すもの（`ファイル | セレクタ`）。直したら外す */
const ALLOWED: string[] = []

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return cssFiles(path)
    return entry.name.endsWith('.css') ? [path] : []
  })
}

function lastCompound(selector: string): string {
  const parts = selector.trim().split(/\s+|\s*[>+~]\s*/)
  return parts[parts.length - 1] ?? ''
}

/** 44px 未満の min-height・height を持つ、押せる部品の規則 */
export function smallTargets(css: string): string[] {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const found: string[] = []
  for (const rule of source.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = rule[1].split(',').map((s) => s.trim().replace(/\s+/g, ' '))
    for (const decl of rule[2].matchAll(/(?:^|[;\s])(min-height|height)\s*:\s*([\d.]+)(px|rem)\b/g)) {
      const px = Number(decl[2]) * (decl[3] === 'rem' ? 16 : 1)
      if (px >= MIN_PX) continue
      for (const selector of selectors) {
        const last = lastCompound(selector)
        if (last.includes('::')) continue
        if (INTERACTIVE.test(` ${last}`)) found.push(`${selector} { ${decl[1]}: ${decl[2]}${decl[3]} }`)
      }
    }
  }
  return found
}

describe('操作部品の高さ（タイムライン以外）', () => {
  it('拾い方: 作った例で、44px 未満の押せる部品だけを拾う', () => {
    const css = `
      .a__close-btn { min-height: 36px; }
      .b .btn { min-height: 2.5rem; }
      .c summary { height: 30px; }
      .d button .icon { height: 16px; }
      .e button::after { height: 2px; }
      .f .btn { min-height: 44px; }
      @media (max-width: 600px) { .g__menu-item { min-height: 40px; } }
    `
    expect(smallTargets(css)).toEqual([
      '.a__close-btn { min-height: 36px }',
      '.b .btn { min-height: 2.5rem }',
      '.c summary { height: 30px }',
      '.g__menu-item { min-height: 40px }',
    ])
  })

  it('タイムライン以外の CSS に、44px 未満の押せる部品が無い', () => {
    const files = cssFiles(srcDir).filter((path) => !relative(srcDir, path).startsWith(join('panels', 'timeline')))
    expect(files.length).toBeGreaterThan(10)
    const found = files.flatMap((path) =>
      smallTargets(readFileSync(path, 'utf8'))
        .map((hit) => `${relative(srcDir, path)} | ${hit}`)
        .filter((hit) => !ALLOWED.some((allowed) => hit.startsWith(allowed))),
    )
    expect(found).toEqual([])
  })

  it('タイムラインでは、共通の期間のプリセットを元の高さに戻している', () => {
    const css = readFileSync(join(srcDir, 'panels', 'timeline', 'TimelinePanel.css'), 'utf8')
    expect(css).toMatch(/\.timeline-panel \.zoned-range-fields__presets \.btn\s*\{\s*min-height: 36px;/)
  })
})
