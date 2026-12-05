import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const e2eDir = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../e2e')

describe('E2E の spec', () => {
  // `E2E_CPU_THROTTLE` は `e2e/fixtures.ts` の `test` にだけ効く。@playwright/test から直接取ると、黙って遅くならない。
  it.each(readdirSync(e2eDir).filter((name) => name.endsWith('.spec.ts')))('%s は test を e2e/fixtures.ts から取る', (name) => {
    const source = readFileSync(path.join(e2eDir, name), 'utf8')
    expect(source).toMatch(/^import \{[^}]*\btest\b[^}]*\} from '\.\/fixtures'$/m)
    expect(source).not.toMatch(/^import \{[^}]*\btest\b[^}]*\} from '@playwright\/test'$/m)
  })
})
