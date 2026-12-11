/** `AbortSignal.any` が無いブラウザでも、どれかが中止されたら中止されるシグナルを返す。 */
export function anySignal(signals: AbortSignal[]): AbortSignal {
  if (typeof AbortSignal.any === 'function') return AbortSignal.any(signals)
  const controller = new AbortController()
  for (const item of signals) {
    if (item.aborted) {
      controller.abort(item.reason)
      break
    }
    item.addEventListener('abort', () => controller.abort(item.reason), { once: true })
  }
  return controller.signal
}

/** `AbortSignal.timeout` が無いブラウザでも、`ms` 後に中止されるシグナルを返す。 */
export function timeoutSignal(ms: number): AbortSignal {
  if (typeof AbortSignal.timeout === 'function') return AbortSignal.timeout(ms)
  const controller = new AbortController()
  setTimeout(() => controller.abort(new DOMException('signal timed out', 'TimeoutError')), ms)
  return controller.signal
}
