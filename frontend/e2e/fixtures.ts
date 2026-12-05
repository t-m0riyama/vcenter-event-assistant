import { test as base } from '@playwright/test'

export * from '@playwright/test'

/**
 * `E2E_CPU_THROTTLE=6` のように倍率を渡すと、各テストのページの CPU をその倍率で遅くする。
 * 負荷で落ちる E2E を手元で再現するためのもので、CI では付けない。spec を書き換えずに
 * `E2E_CPU_THROTTLE=6 npx playwright test e2e/timeline-navigation.spec.ts --repeat-each 3` で流せる。
 * spec は `test` をこのファイルから import する（`src/test/e2eFixtures.test.ts` が守る）。
 */
const cpuThrottleRate = Number(process.env.E2E_CPU_THROTTLE || '1')
if (!Number.isFinite(cpuThrottleRate) || cpuThrottleRate < 1) {
  // `6x` などを黙って無視すると、遅くしたつもりで流してしまう。
  throw new Error(`E2E_CPU_THROTTLE は 1 以上の数で渡す（今の値: ${process.env.E2E_CPU_THROTTLE}）`)
}

export const test = base.extend({
  page: async ({ page }, use) => {
    if (cpuThrottleRate > 1) {
      const cdp = await page.context().newCDPSession(page)
      await cdp.send('Emulation.setCPUThrottlingRate', { rate: cpuThrottleRate })
    }
    await use(page)
  },
})
