import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

/**
 * 地と文字の色の組を、明暗の両テーマで確かめる。
 *
 * 拾う組は次の 2 通り（どちらも 1 つの規則の中に書かれたもの）。
 * - `background`（`background-color`）の `var(...)` と、文字色の `var(...)` または白の組。
 * - `--<名前>-fill` と `--<名前>-text` の組（印の塗りと文字を変数で渡す部品）。
 *
 * 白文字の下限は 4.5:1、ほかの組の下限は 3:1。本文の基準（4.5:1）に届かない既存のバッジがあるため、ここでは
 * 「塗りと文字がほぼ同じ色で読めない」誤りを捕まえる下限にしている。警告の印で、明るいテーマの
 * `--color-warning-fill` と `--color-warning-text` が同じ色になり、件数が読めなかった（PR #462）。
 */
const MIN_CONTRAST = 3

/** 3:1 に届かないと分かっていて残している組。直したら外す。 */
const KNOWN_LOW_CONTRAST = new Set<string>([])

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
  if (text.toLowerCase() === 'white') return [255, 255, 255]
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

// 重大バッジの塗りは白文字と組み合わせる。暗い面に置く図形は --color-critical-figure を使う。
const contrastPairs = [
  ['--color-text-primary', '--color-background-elevated', 4.5],
  ['--color-text-primary', '--color-background-secondary', 4.5],
  // 調査の見出しで、畳んだ注記の要約に使う。
  ['--color-text-primary', '--color-warning-surface', 4.5],
  ['--color-text-primary', '--color-page-background', 4.5],
  ['--color-text-secondary', '--color-background-elevated', 4.5],
  ['--color-text-secondary', '--color-background-secondary', 4.5],
  ['--color-text-secondary', '--color-gray-100', 4.5],
  ['--color-accent-text', '--color-background-elevated', 4.5],
  ['--color-accent-text', '--color-primary-50', 4.5],
  // 行内のリンク（.timeline-link など）・選択中のタブの文字（Issue #504）。
  ['--color-accent-text', '--color-gray-50', 4.5],
  ['--color-accent-text', '--color-page-background', 4.5],
  ['--color-accent-text', '--color-error-surface', 4.5],
  // 「成功」などの文字（Issue #504）。
  ['--color-success-text', '--color-background-elevated', 4.5],
  ['--color-success-text', '--color-background-secondary', 4.5],
  // 調査の見出しの「次にすること」の文。
  ['--color-text-primary', '--color-primary-50', 4.5],
  // 手掛かりのタブと時刻順の開閉のフォーカス枠。
  ['--color-accent-text', '--color-background-secondary', 3],
  ['--color-on-primary', '--color-primary-fill', 4.5],
  ['--color-on-primary', '--color-primary-fill-hover', 4.5],
  ['--color-on-critical', '--color-critical', 4.5],
  ['--color-error-text', '--color-background-elevated', 4.5],
  ['--color-error-text', '--color-background-secondary', 4.5],
  ['--color-error-text', '--color-error-surface', 4.5],
  ['--color-warning-text', '--color-background-elevated', 4.5],
  ['--color-warning-text', '--color-background-secondary', 4.5],
  ['--color-warning-text', '--color-warning-surface', 4.5],
  ['--color-success-text', '--color-success-surface', 4.5],
  ['--color-disabled-text', '--color-disabled-surface', 4.5],
  ['--color-control-border', '--color-background-elevated', 3],
  ['--color-control-border', '--color-background-secondary', 3],
  // タイムラインの再集計中の破線。
  ['--color-text-secondary', '--color-background-elevated', 3],
  ['--color-critical-figure', '--color-background-elevated', 3],
  ['--color-critical-figure', '--color-gray-100', 3],
  ['--color-warning-figure', '--color-background-elevated', 3],
  ['--color-warning-figure', '--color-gray-100', 3],
  ['--color-error', '--color-background-elevated', 3],
  ['--color-error', '--color-error-surface', 3],
  ['--color-error', '--color-gray-100', 3],
  ['--color-warning-fill', '--color-warning-surface', 3],
  ['--color-warning-fill', '--color-gray-100', 3],
  ['--color-timeline-other', '--color-background-elevated', 3],
  ['--color-timeline-notable', '--color-background-elevated', 3],
  ['--color-timeline-alert', '--color-background-elevated', 3],
  ['--color-timeline-log', '--color-background-elevated', 3],
  // メトリクス帯は濃淡で区間数を示すため、半透明時は例外とし、不透明時の色に 3:1 を求める。
  ['--color-timeline-metric', '--color-background-elevated', 3],
] as const

const themes = themeTokens()

it('明暗の配色で定義した文字・図形・輪郭のトークンがコントラスト表に揃う', () => {
  const names = new Set(Object.values(themes).flatMap((tokens) => Object.keys(tokens)))
  const foregrounds = new Set<string>(contrastPairs.map(([foreground]) => foreground))
  const foregroundPattern = /^--color-(?:text-.+|on-.+|.+-(?:text|figure)|timeline-.+|control-border)$/
  const missing = [...names].filter((name) => {
    // 主ボタンなどの塗りは、白文字を載せる面として 4.5:1 の組で確かめる。
    if (/^--color-primary-fill(?:-|$)/.test(name)) {
      return !contrastPairs.some(([foreground, background, minimum]) =>
        foreground === '--color-on-primary' && background === name && minimum === 4.5,
      )
    }
    return foregroundPattern.test(name) && !foregrounds.has(name)
  })
  expect(missing).toEqual([])
})

describe.each(Object.entries(themes))('%s テーマの名前付きトークン', (_theme, tokens) => {
  const surface = resolveColor('var(--color-background-elevated)', tokens, [255, 255, 255])
  it.each(contrastPairs)('%s / %s は %s:1 以上', (foreground, background, minimum) => {
    const fill = resolveColor(`var(${background})`, tokens, surface)
    const textOrFigure = resolveColor(`var(${foreground})`, tokens, fill)
    expect(contrast(textOrFigure, fill)).toBeGreaterThanOrEqual(minimum)
  })
})

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return cssFiles(path)
    return entry.name.endsWith('.css') && entry.name !== 'variables.css' ? [path] : []
  })
}

/** テストを除く TS・TSX のソース（インラインの style の検査に使う）。 */
function tsxSources(): { file: string; text: string }[] {
  const walk = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) return walk(path)
      return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [path] : []
    })
  return walk(srcDir).map((path) => ({ file: relative(srcDir, path), text: readFileSync(path, 'utf8') }))
}

type Pair = { where: string; background: string; foreground: string }

/** 1 つの規則の中にある、地と文字の色の組を拾う。 */
function colorPairs(css: string, file: string): Pair[] {
  const pairs: Pair[] = []
  for (const [, selectorText, body] of stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const where = `${file} ${selectorText.trim().split('\n').pop()!.trim()}`
    const background = body.match(/(?:^|[;\n])\s*background(?:-color)?\s*:\s*(var\([^;]+\))\s*;/)
    const foreground = body.match(/(?:^|[;\n])\s*color\s*:\s*(var\([^;]+\)|white|#fff(?:fff)?)\s*;/i)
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

function minimumTextContrast(text: Rgb): number {
  return text.every((channel) => channel === 255) ? 4.5 : MIN_CONTRAST
}

describe('地と文字の色の組', () => {
  const sources = cssFiles(srcDir).map((path) => ({ file: relative(srcDir, path), css: readFileSync(path, 'utf8') }))
  // 部品の中で定義する変数（--marker-fill など）を参照する規則は、トークンだけでは解決できない。
  // それらは、変数を渡す側の規則（-fill と -text の組）で確かめる
  const localProperties = new Set(sources.flatMap(({ css }) => Object.keys(declarations(stripComments(css)))))
  const usesLocalProperty = ({ background, foreground }: Pair) =>
    [background, foreground].some((value) => [...value.matchAll(/var\((--[\w-]+)/g)].some(([, name]) => localProperties.has(name) && !(name in themes.light)))
  const pairs = sources.flatMap(({ file, css }) => colorPairs(css, file)).filter((pair) => !usesLocalProperty(pair))

  it('文字に塗り用の青・緑を直接使わない（文字は --color-accent-text・--color-success-text）', () => {
    // 折れ線の図形（currentColor で描く）は文字ではないので 3:1 で足りる
    const figures = new Set(['panels/summary/SummaryPanel.css .stat__spark'])
    const inline = tsxSources()
      .filter(({ text }) => /color\s*:\s*['"`]var\(\s*--color-(?:primary|success)\s*[,)]/.test(text))
      .map(({ file }) => `${file} (inline style)`)
    const found = inline.concat(sources.flatMap(({ file, css }) =>
      [...stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)]
        .filter(([, , body]) => /(?:^|[;\n])\s*color\s*:\s*var\(\s*--color-(?:primary|success)\s*[,)]/.test(body))
        .map(([, selectorText]) => `${file} ${selectorText.trim().split('\n').pop()!.trim()}`)
        .filter((where) => !figures.has(where)),
    ))
    expect(found).toEqual([])
  })

  it('variables.css に定義のない --color-* を参照しない', () => {
    const defined = new Set(Object.keys(themes.light).concat(Object.keys(themes.dark)))
    const files = [
      ...cssFiles(srcDir).map((path) => ({ file: relative(srcDir, path), text: readFileSync(path, 'utf8') })),
      ...tsxSources(),
    ]
    // コメントに書いた古い名前では落とさない（CSS も TS も /* */ と // を除く）
    const undefinedRefs = files.flatMap(({ file, text }) =>
      [...stripComments(text).replace(/(^|[^:])\/\/.*$/gm, '$1').matchAll(/var\(\s*(--color-[\w-]+)/g)]
        .map(([, name]) => name)
        .filter((name) => !defined.has(name))
        .map((name) => `${file} ${name}`),
    )
    expect(undefinedRefs).toEqual([])
  })

  it('エラーの文字に図形用の赤を直接使わない', () => {
    const usesFigureColorForText = sources
      .filter(({ css }) => /(?:^|[;{])\s*color\s*:\s*var\(\s*--color-error\s*\)/m.test(stripComments(css)))
      .map(({ file }) => file)
    expect(usesFigureColorForText).toEqual([])
  })

  it.each([
    ['styles/forms.css', '.btn--filled', 'color: var(--color-on-primary)'],
    ['styles/forms.css', '.btn--filled', 'background: var(--color-primary-fill)'],
    ['styles/forms.css', '.btn--filled', 'border-color: var(--color-primary-fill)'],
    ['styles/forms.css', '.btn--filled:hover', 'background: var(--color-primary-fill-hover)'],
    ['styles/forms.css', '.btn--filled:hover', 'border-color: var(--color-primary-fill-hover)'],
    ['styles/forms.css', 'input:not([type="checkbox"]),\nselect,\ntextarea', 'border: 1px solid var(--color-control-border)'],
    ['styles/forms.css', 'input:not([type="checkbox"]):hover:not(:focus-visible),\nselect:hover:not(:focus-visible),\ntextarea:hover:not(:focus-visible)', 'border-color: var(--color-text-secondary)'],
    ['styles/forms.css', '.btn--gray', 'border-color: var(--color-control-border)'],
    ['styles/forms.css', '.disabled-action > .hint', 'margin: 0'],
    ['styles/forms.css', '.disabled-action > .btn:disabled', 'color: var(--color-disabled-text)'],
    ['styles/forms.css', '.disabled-action > .btn:disabled', 'background: var(--color-disabled-surface)'],
    ['styles/forms.css', '.disabled-action > .btn:disabled', 'opacity: 1'],
    ['styles/badges.css', '.badge--info', 'color: var(--color-accent-text)'],
    ['styles/badges.css', '.badge--success', 'color: var(--color-success-text)'],
    ['styles/badges.css', '.badge--success', 'background: var(--color-success-surface)'],
    ['styles/badges.css', '.badge--warning', 'background: var(--color-warning-surface)'],
    ['styles/badges.css', '.score-badge--elevated', 'background: var(--color-warning-surface)'],
    ['App.css', '.tab-attention-dot', 'background: var(--color-critical-figure)'],
    ['panels/timeline/TimelinePanel.css', ".timeline-highlights__tabs [aria-selected='true']", 'background: var(--color-primary-50)'],
    ['panels/timeline/TimelinePanel.css', ".timeline-highlights__tabs [aria-selected='true']", 'color: var(--color-accent-text)'],
  ])('%s の %s は %s を使う', (file, selector, declaration) => {
    const css = sources.find((source) => source.file === file)?.css ?? ''
    const rule = [...stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)]
      .find(([, selectors]) => selectors.trim() === selector)
    expect(rule?.[2].split(';').map((value) => value.trim())).toContain(declaration)
  })

  it('組を拾えている（拾い方が壊れて 0 件で通らないように）', () => {
    expect(pairs.length).toBeGreaterThan(20)
    expect(pairs.map(({ where }) => where)).toContain('panels/timeline/TimelinePanel.css .timeline-item-marker--warning')
    expect(pairs).toContainEqual(expect.objectContaining({
      where: "panels/settings/PluginSetupPanel.css .plugin-setup-steps li[aria-current='step'] span",
      foreground: 'white',
    }))
  })

  it('明暗の両テーマで白文字は 4.5:1、ほかの組は 3:1 以上ある', () => {
    const failures: string[] = []
    for (const { where, background, foreground } of pairs) {
      for (const theme of ['light', 'dark'] as const) {
        const tokens = themes[theme]
        const page = resolveColor('var(--color-background-elevated)', tokens, [255, 255, 255])
        const fill = resolveColor(background, tokens, page)
        const text = resolveColor(foreground, tokens, fill)
        const ratio = contrast(fill, text)
        const key = `${where} ${theme}`
        if (ratio < minimumTextContrast(text) && !KNOWN_LOW_CONTRAST.has(key)) {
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
        const text = resolveColor(foreground, tokens, fill)
        return contrast(fill, text) < minimumTextContrast(text) ? [`${where} ${theme}`] : []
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
