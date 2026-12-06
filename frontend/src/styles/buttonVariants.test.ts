import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'

/**
 * `.btn` だけでは色も背景も決まらず、ブラウザ既定のボタンの灰色で描かれて他のボタンと揃わない。
 * 見た目は修飾（`btn--filled`・`btn--gray`・`btn--outline`・`btn--danger`）で必ず決める。
 */
const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..')

/** 専用の CSS で見た目を決めているので、修飾なしでよいクラス */
const ALLOWED = ['timeline-investigation-header__step']

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(path)
    return entry.name.endsWith('.tsx') && !entry.name.endsWith('.test.tsx') ? [path] : []
  })
}

/** 文字列リテラル（'…'・"…"・`…`）のうち、語として `btn` を含むもの */
function classStrings(source: string): string[] {
  return [...source.matchAll(/(['"`])((?:(?!\1)[^\n])*)\1/g)]
    .map((match) => match[2])
    .filter((text) => /(^|\s)btn(\s|$)/.test(text))
}

function unstyledButtons(): string[] {
  return sourceFiles(srcDir).flatMap((file) => {
    const source = readFileSync(file, 'utf8')
    return classStrings(source)
      .filter((text) => !/(^|\s)btn--[\w-]+/.test(text) && !text.includes('${'))
      .filter((text) => !ALLOWED.some((name) => text.split(/\s+/).includes(name)))
      .map((text) => `${relative(srcDir, file)}: "${text}"`)
  })
}

it('btn には見た目の修飾（btn--*）を必ず付ける', () => {
  expect(unstyledButtons()).toEqual([])
})

it('素の btn を拾える（拾い方が壊れて 0 件で通らないように）', () => {
  const sample = `<button className="btn">a</button><button className={x ? 'btn btn--gray' : 'btn'}>b</button>`
  expect(classStrings(sample)).toEqual(['btn', 'btn btn--gray', 'btn'])
})
