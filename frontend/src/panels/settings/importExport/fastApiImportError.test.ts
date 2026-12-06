import { describe, expect, it } from 'vitest'

import { ApiError, NetworkError } from '../../../api'

import { formatImportApiError } from './fastApiImportError'

const apiError = (status: number, detail: unknown, message = 'm') => new ApiError(message, status, null, null, detail)

describe('formatImportApiError', () => {
  it('ネットワーク失敗を日本語に変換する', () => {
    expect(formatImportApiError(new NetworkError(new TypeError('Failed to fetch')))).toContain('ネットワーク')
    expect(formatImportApiError(new TypeError('Failed to fetch'))).toContain('ネットワーク')
  })

  it('既知 detail を apiDetailJa で置換する', () => {
    const msg = formatImportApiError(apiError(400, 'duplicate event_type in rules'), {
      apiDetailJa: {
        'duplicate event_type in rules': '重複しています',
      },
    })
    expect(msg).toBe('重複しています')
  })

  it('422 は format422Message に、検証エラーを「項目: 理由」にして渡す', () => {
    const detail = [{ type: 'string_type', loc: ['body', 'rules', 0, 'event_type'], msg: 'Input should be a valid string' }]
    const msg = formatImportApiError(apiError(422, detail), {
      format422Message: (text) => `422:${text ?? 'none'}`,
    })
    expect(msg).toBe('422:rules.0.event_type: 文字列で入力してください')
  })

  it('未知の 400 の detail は理由として添える', () => {
    expect(formatImportApiError(apiError(400, '別の理由'))).toBe('リクエストを受け付けられませんでした。別の理由')
  })

  it('500 以上はサーバーエラーメッセージを返す', () => {
    expect(formatImportApiError(apiError(503, 'unavailable'))).toContain('サーバー側でエラー')
  })
})
