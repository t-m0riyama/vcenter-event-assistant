import { describe, expect, it } from 'vitest'

import { ApiError } from '../../api'
import { formatAlertRulesImportApiError } from './alertRulesImportErrors'

describe('アラートルールのインポートエラー', () => {
  it.each([
    'unknown event_pattern pattern_ids: future, removed',
    [{ type: 'value_error', loc: ['body', 'rules', 1], msg: 'Value error, unknown event_pattern pattern_ids: future, removed' }],
  ])('HTTP 422 の詳細から未定義の障害パターン ID を取り出す', (detail) => {
    const error = new ApiError('m', 422, null, null, detail)
    expect(formatAlertRulesImportApiError(error)).toBe(
      '未定義の障害パターン ID が指定されています（future, removed）。',
    )
  })
})
