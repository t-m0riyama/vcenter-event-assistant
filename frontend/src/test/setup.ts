import { cleanup, configure } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { afterEach, vi } from 'vitest'
import { installFastIntlDateTimeFormatForTests } from './intlDateTimeFormatForTests'
import { resetTimelineConditionShareForTests } from '../hooks/timelineConditionShare'

installFastIntlDateTimeFormatForTests()

// findBy* と waitFor の待ちの既定（1 秒）は、全件を並べて流す負荷の高いときに足りずに落ちていた（Issue #479）。
configure({ asyncUtilTimeout: 3000 })

// Global localStorage / sessionStorage mock for happy-dom environment
const localStore: Record<string, string> = {}
const sessionStore: Record<string, string> = {}

function createStorageMock(store: Record<string, string>) {
  return {
    getItem: vi.fn((key: string) => store[key] || null),
    setItem: vi.fn((key: string, value: string) => {
      store[key] = value
    }),
    clear: vi.fn(() => {
      for (const key in store) delete store[key]
    }),
    removeItem: vi.fn((key: string) => {
      delete store[key]
    }),
    // 入っている件数を返す（常に 0 だと、length で空を確かめるテストが空振りする）。
    get length() {
      return Object.keys(store).length
    },
    key: vi.fn((index: number) => Object.keys(store)[index] || null),
  }
}

vi.stubGlobal('localStorage', createStorageMock(localStore))
vi.stubGlobal('sessionStorage', createStorageMock(sessionStore))

afterEach(() => {
  cleanup()
  // タイムラインの読み込み済みの条件はパネルの外（モジュール）に持つので、テストの間で持ち越さない
  resetTimelineConditionShareForTests()
})
