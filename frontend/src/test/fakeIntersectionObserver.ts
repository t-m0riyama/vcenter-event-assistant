import { act } from '@testing-library/react'
import { vi } from 'vitest'

/**
 * テスト用の IntersectionObserver。`vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)` で差し替え、
 * {@link fireIntersection} で番兵の要素の交差を届ける。
 */
export class FakeIntersectionObserver {
  static instances: FakeIntersectionObserver[] = []
  readonly targets = new Set<Element>()
  readonly callback: IntersectionObserverCallback
  readonly disconnect = vi.fn(() => {
    this.targets.clear()
    FakeIntersectionObserver.instances = FakeIntersectionObserver.instances.filter((o) => o !== this)
  })

  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback
    FakeIntersectionObserver.instances.push(this)
  }

  observe(target: Element) {
    this.targets.add(target)
  }

  unobserve(target: Element) {
    this.targets.delete(target)
  }

  takeRecords(): IntersectionObserverEntry[] {
    return []
  }

  static reset() {
    FakeIntersectionObserver.instances = []
  }
}

/**
 * 要素の交差を届ける。`top` は要素の上端の画面上の位置（root の上端は 0）。
 * 画面の上へ出たときは `isIntersecting: false, top: -10` のように渡す。
 */
export function fireIntersection(target: Element, { isIntersecting, top }: { isIntersecting: boolean; top: number }) {
  const observers = FakeIntersectionObserver.instances.filter((o) => o.targets.has(target))
  if (observers.length === 0) throw new Error('この要素を見ている IntersectionObserver がありません')
  const rect = { top, bottom: top + 1, left: 0, right: 0, width: 0, height: 1, x: 0, y: top } as DOMRectReadOnly
  const rootBounds = { top: 0, bottom: 768, left: 0, right: 1366, width: 1366, height: 768, x: 0, y: 0 } as DOMRectReadOnly
  act(() => {
    for (const observer of observers) {
      observer.callback([{
        target,
        isIntersecting,
        boundingClientRect: rect,
        intersectionRect: isIntersecting ? rect : ({ ...rect, height: 0 } as DOMRectReadOnly),
        intersectionRatio: isIntersecting ? 1 : 0,
        rootBounds,
        time: 0,
      }], observer as unknown as IntersectionObserver)
    }
  })
}
