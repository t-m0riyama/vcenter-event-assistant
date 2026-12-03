import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

/**
 * 地と文字の色の組を、明暗の両テーマで確かめる。
 *
 * 拾う組は次の 2 通り（どちらも 1 つの規則の中に書かれたもの）。
 * - `background`（`background-color`）と `color` を、どちらも `var(...)` で指定した組。
 * - `--<名前>-fill` と `--<名前>-text` の組（印の塗りと文字を変数で渡す部品）。
 *
 * 下限は 3:1。本文の基準（4.5:1）に届かない既存のバッジやボタンがあるため、ここでは
 * 「塗りと文字がほぼ同じ色で読めない」誤りを捕まえる下限にしている。警告の印で、明るいテーマの
 * `--color-warning-fill` と `--color-warning-text` が同じ色になり、件数が読めなかった（PR #462）。
 */
const MIN_CONTRAST = 3

/** 3:1 に届かないと分かっていて残している組。直したら外す。 */
const KNOWN_LOW_CONTRAST = new Set([
  // 定義の無い --color-fill-secondary の予備の明るい地を、暗いテーマでも使っている
  'App.css .mock-mode-banner dark',
])

const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..')
const stripComments = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '')

type Tokens = Record<string, string>
type Rgb = [number, number, number]

function declarations(body: string): Tokens {
  return Object.fromEntries(
    [...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map(([, name, value]) => [name, value.replace(/\s+/g, ' ').trim()]),
  )
}

function themeTokens(): Record<'light' | 'dark', Tokens> {
  const css = stripComments(readFileSync(join(srcDir, 'styles', 'variables.css'), 'utf8'))
  const block = (selector: string) => {
    const start = css.indexOf('{', css.indexOf(selector))
    return css.slice(start + 1, css.indexOf('\n}', start))
  }
  const light = declarations(block(':root'))
  return { light, dark: { ...light, ...declarations(block("html[data-theme='dark']")) } }
}

/** 括弧の外のカンマで分ける。 */
function splitArgs(text: string): string[] {
  const parts: string[] = []
  let depth = 0
  let current = ''
  for (const ch of text) {
    if (ch === '(') depth++
    if (ch === ')') depth--
    if (ch === ',' && depth === 0) {
      parts.push(current.trim())
      current = ''
    } else {
      current += ch
    }
  }
  parts.push(current.trim())
  return parts
}

/** 色を RGB に解決する。半透明の色は `base`（テーマの地）の上で合成する。 */
function resolveColor(value: string, tokens: Tokens, base: Rgb): Rgb {
  const text = value.trim()
  const reference = text.match(/^var\((--[\w-]+)(?:,\s*(.*))?\)$/)
  if (reference) {
    const next = tokens[reference[1]] ?? reference[2]
    if (next === undefined) throw new Error(`未定義のトークン ${reference[1]}`)
    return resolveColor(next, tokens, base)
  }
  if (text.startsWith('#')) {
    let hex = text.slice(1)
    if (hex.length === 3) hex = [...hex].map((c) => c + c).join('')
    return [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb
  }
  const rgb = text.match(/^rgba?\(([^)]*)\)$/)
  if (rgb) {
    const [r, g, b, a = '1'] = rgb[1].split(',').map((part) => part.trim())
    const alpha = Number(a)
    return [r, g, b].map((channel, i) => Number(channel) * alpha + base[i] * (1 - alpha)) as Rgb
  }
  const mix = text.match(/^color-mix\(\s*in srgb\s*,(.*)\)$/)
  if (mix) {
    const [first, second] = splitArgs(mix[1]).map((part) => part.match(/^(.*?)(?:\s+([\d.]+)%)?$/)!)
    const colorA = resolveColor(first[1], tokens, base)
    const colorB = resolveColor(second[1], tokens, base)
    const weightA = first[2] !== undefined ? Number(first[2]) / 100 : second[2] !== undefined ? 1 - Number(second[2]) / 100 : 0.5
    return colorA.map((channel, i) => channel * weightA + colorB[i] * (1 - weightA)) as Rgb
  }
  throw new Error(`解決できない色 ${text}`)
}

function contrast(a: Rgb, b: Rgb): number {
  const luminance = (color: Rgb) => {
    const [r, g, bl] = color.map((channel) => {
      const c = channel / 255
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl
  }
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return cssFiles(path)
    return entry.name.endsWith('.css') && entry.name !== 'variables.css' ? [path] : []
  })
}

type Pair = { where: string; background: string; foreground: string }

/** 1 つの規則の中にある、地と文字の色の組を拾う。 */
function colorPairs(css: string, file: string): Pair[] {
  const pairs: Pair[] = []
  for (const [, selectorText, body] of stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const where = `${file} ${selectorText.trim().split('\n').pop()!.trim()}`
    const background = body.match(/(?:^|[;\n])\s*background(?:-color)?\s*:\s*(var\([^;]+\))\s*;/)
    const foreground = body.match(/(?:^|[;\n])\s*color\s*:\s*(var\([^;]+\))\s*;/)
    if (background && foreground) pairs.push({ where, background: background[1], foreground: foreground[1] })
    const vars = declarations(body)
    for (const [name, value] of Object.entries(vars)) {
      const prefix = name.match(/^(--[\w-]+)-fill$/)?.[1]
      const text = prefix && vars[`${prefix}-text`]
      if (text) pairs.push({ where, background: value, foreground: text })
    }
  }
  return pairs
}

describe('地と文字の色の組', () => {
  const themes = themeTokens()
  const sources = cssFiles(srcDir).map((path) => ({ file: relative(srcDir, path), css: readFileSync(path, 'utf8') }))
  // 部品の中で定義する変数（--marker-fill など）を参照する規則は、トークンだけでは解決できない。
  // それらは、変数を渡す側の規則（-fill と -text の組）で確かめる
  const localProperties = new Set(sources.flatMap(({ css }) => Object.keys(declarations(stripComments(css)))))
  const usesLocalProperty = ({ background, foreground }: Pair) =>
    [background, foreground].some((value) => [...value.matchAll(/var\((--[\w-]+)/g)].some(([, name]) => localProperties.has(name) && !(name in themes.light)))
  const pairs = sources.flatMap(({ file, css }) => colorPairs(css, file)).filter((pair) => !usesLocalProperty(pair))

  it('組を拾えている（拾い方が壊れて 0 件で通らないように）', () => {
    expect(pairs.length).toBeGreaterThan(20)
    expect(pairs.map(({ where }) => where)).toContain('panels/timeline/TimelinePanel.css .timeline-item-marker--warning')
  })

  it(`明暗の両テーマで ${MIN_CONTRAST}:1 以上ある`, () => {
    const failures: string[] = []
    for (const { where, background, foreground } of pairs) {
      for (const theme of ['light', 'dark'] as const) {
        const tokens = themes[theme]
        const page = resolveColor('var(--color-background-elevated)', tokens, [255, 255, 255])
        const fill = resolveColor(background, tokens, page)
        const ratio = contrast(fill, resolveColor(foreground, tokens, fill))
        const key = `${where} ${theme}`
        if (ratio < MIN_CONTRAST && !KNOWN_LOW_CONTRAST.has(key)) {
          failures.push(`${key}: ${background} の上の ${foreground} が ${ratio.toFixed(2)}:1`)
        }
      }
    }
    expect(failures).toEqual([])
  })

  it('例外の一覧に、もう直った組を残さない', () => {
    const lowNow = new Set(
      pairs.flatMap(({ where, background, foreground }) => (['light', 'dark'] as const).flatMap((theme) => {
        const tokens = themes[theme]
        const page = resolveColor('var(--color-background-elevated)', tokens, [255, 255, 255])
        const fill = resolveColor(background, tokens, page)
        return contrast(fill, resolveColor(foreground, tokens, fill)) < MIN_CONTRAST ? [`${where} ${theme}`] : []
      })),
    )
    expect([...KNOWN_LOW_CONTRAST].filter((key) => !lowNow.has(key))).toEqual([])
  })

  it('塗りと文字が同じ色の組を捕まえる', () => {
    const tokens = { ...themes.light, '--color-warning-fill': 'var(--color-warning-text)' }
    const [pair] = colorPairs(
      '.x { --marker-fill: var(--color-warning-fill); --marker-text: var(--color-warning-text); }',
      'x.css',
    )
    const fill = resolveColor(pair.background, tokens, [255, 255, 255])
    expect(contrast(fill, resolveColor(pair.foreground, tokens, fill))).toBeLessThan(MIN_CONTRAST)
  })
})
