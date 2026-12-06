import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'

/**
 * `.btn` だけでは色も背景も決まらず、ブラウザ既定のボタンの灰色で描かれて他のボタンと揃わない。
 * 見た目は forms.css で色を決めている修飾（`btn--filled`・`btn--gray`・`btn--outline`・`btn--danger`）で必ず決める。
 *
 * 前提: クラスは 1 行の文字列リテラルで書く（複数行の文字列や、配列を join して組む形は拾わない）。
 */
const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..')

/** 専用の CSS で見た目を決めているので、修飾なしでよいクラス */
const ALLOWED = ['timeline-investigation-header__step']

/** forms.css で色（color か background）を決めている btn の修飾 */
function colourModifiers(): string[] {
  const css = readFileSync(join(srcDir, 'styles', 'forms.css'), 'utf8')
  return [...css.matchAll(/^\.(btn--[\w-]+)\s*\{([^}]*)\}/gm)]
    .filter((match) => /(^|\s)(color|background):/.test(match[2]))
    .map((match) => match[1])
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(path)
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [path] : []
  })
}

/** 文字列リテラル（'…'・"…"・`…`）のうち、語として `btn` を含むもの */
function classStrings(source: string): string[] {
  return [...source.matchAll(/(['"`])((?:(?!\1)[^\n])*)\1/g)]
    .map((match) => match[2])
    .filter((text) => /(^|\s)btn(\s|$)/.test(text))
}

/**
 * 色の修飾が必ず付くか。テンプレート文字列は `${…}` を除いた部分に修飾があるか、
 * `${…}` の中の文字列がすべて（2 つ以上）修飾を含むとき（三項演算子のどちらの枝でも付く）に認める。
 */
function hasModifier(text: string, modifiers: string[]): boolean {
  const has = (part: string) => part.split(/\s+/).some((name) => modifiers.includes(name))
  const expressions = [...text.matchAll(/\$\{([^}]*)\}/g)].map((match) => match[1])
  if (has(text.replace(/\$\{[^}]*\}/g, ' '))) return true
  const branches = expressions.flatMap((expression) => [...expression.matchAll(/(['"])((?:(?!\1).)*)\1/g)].map((m) => m[2]))
  return branches.length >= 2 && branches.every(has)
}

function unstyledButtons(): string[] {
  const modifiers = colourModifiers()
  return sourceFiles(srcDir).flatMap((file) =>
    classStrings(readFileSync(file, 'utf8'))
      .filter((text) => !hasModifier(text, modifiers))
      .filter((text) => !ALLOWED.some((name) => text.split(/\s+/).includes(name)))
      .map((text) => `${relative(srcDir, file)}: "${text}"`),
  )
}

it('btn には色を決める修飾を必ず付ける', () => {
  expect(unstyledButtons()).toEqual([])
})

it('色を決める修飾を forms.css から読める', () => {
  expect(colourModifiers().sort()).toEqual(['btn--danger', 'btn--filled', 'btn--gray', 'btn--outline'])
})

it('素の btn を拾える（拾い方が壊れて 0 件で通らないように）', () => {
  const sample = `<button className="btn">a</button><button className={x ? 'btn btn--gray' : 'btn'}>b</button>`
  expect(classStrings(sample)).toEqual(['btn', 'btn btn--gray', 'btn'])
})

it('修飾の判定: 綴りの誤り・片方の枝だけの修飾を通さない', () => {
  const modifiers = colourModifiers()
  expect(hasModifier('btn btn--grey', modifiers)).toBe(false)
  expect(hasModifier("btn ${on ? 'btn--filled' : ''}", modifiers)).toBe(false)
  expect(hasModifier('btn ${extra}', modifiers)).toBe(false)
  expect(hasModifier("btn ${on ? 'btn--filled' : 'btn--gray'}", modifiers)).toBe(true)
  expect(hasModifier('btn btn--gray ${extra}', modifiers)).toBe(true)
})
