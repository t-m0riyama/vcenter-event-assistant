import { describe, expect, it } from 'vitest'

import { LEVEL_LABELS } from '../panels/timeline/timelineLabels'
import { SEVERITY_LABELS, severityLabel } from './severityLabels'

describe('severityLabel', () => {
  it.each([
    ['info', '情報'], ['warning', '警告'], ['error', 'エラー'], ['critical', 'クリティカル'],
    [' WARNING ', '警告'], ['Error', 'エラー'],
  ])('shows %j as %s', (raw, label) => {
    expect(severityLabel(raw)).toBe(label)
  })

  it.each(['warn', 'err', 'crit', 'panic', 'fatal', 'alert', 'emerg', 'debug', 'verbose', 'custom'])(
    'keeps %j, which has no word of its own',
    (raw) => {
      expect(severityLabel(` ${raw} `)).toBe(raw)
    },
  )

  it('uses the same words as the timeline', () => {
    expect(LEVEL_LABELS).toEqual(SEVERITY_LABELS)
  })
})
