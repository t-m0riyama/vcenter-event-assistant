import { describe, expect, it } from 'vitest'
import { missingOrDuplicatedCatalogKeys } from './metricCatalogOptions'

function options(...keys: string[]): HTMLOptionElement[] {
  return keys.map(key => {
    const option = document.createElement('option')
    option.value = key
    return option
  })
}

describe('metrics catalog options', () => {
  it('accepts one option per catalog key and allows additional built-in options', () => {
    expect(missingOrDuplicatedCatalogKeys(options('a', 'b', 'fallback'), ['b', 'a'])).toEqual([])
  })

  it('finds missing and repeated catalog keys even when the total option count matches', () => {
    const catalog = ['host.cpu.usage_pct', 'metric.missing', 'metric.repeated']
    expect(missingOrDuplicatedCatalogKeys(
      options('host.cpu.usage_pct', 'metric.repeated', 'metric.repeated'), catalog,
    )).toEqual(['metric.missing', 'metric.repeated'])
  })
})
