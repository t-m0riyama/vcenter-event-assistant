/** Playwright の evaluateAll に渡すため、外部の変数を参照しない。 */
export function missingOrDuplicatedCatalogKeys(options: Element[], catalogKeys: string[]): string[] {
  const counts = new Map<string, number>()
  for (const option of options as HTMLOptionElement[]) {
    counts.set(option.value, (counts.get(option.value) ?? 0) + 1)
  }
  return [...new Set(catalogKeys)].filter(key => counts.get(key) !== 1)
}
