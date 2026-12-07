/**
 * @vitest-environment happy-dom
 */
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES,
  destructiveImportConfirmOptions,
} from './confirmDestructiveImport'

function messageText(options: ReturnType<typeof destructiveImportConfirmOptions>): string {
  const { container } = render(<>{options?.message}</>)
  return container.textContent ?? ''
}

describe('destructiveImportConfirmOptions', () => {
  it('「ファイルに含まれない項目を削除」がオフなら確認しない（null）', () => {
    expect(destructiveImportConfirmOptions(false, 0, 'rules.json', ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES)).toBeNull()
  })

  it('空のファイルなら、既存の項目がすべて削除されることを、ファイル名を添えて確かめる', () => {
    const options = destructiveImportConfirmOptions(true, 0, 'empty.json', ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES)
    expect(options).toMatchObject({ title: 'アラートルールの取り込み', confirmLabel: '取り込む', danger: true })
    expect(messageText(options)).toBe(
      'ファイル「empty.json」にはアラートルールが含まれていません。' +
        '取り込むと、既存のアラートルールがすべて削除されます。この操作は元に戻せません。',
    )
  })

  it('項目があるファイルなら、件数と、ファイルに含まれない項目が削除されることを確かめる', () => {
    const options = destructiveImportConfirmOptions(true, 3, 'rules.json', ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES)
    expect(messageText(options)).toBe(
      'ファイル「rules.json」の 3 件を取り込みますか？' +
        'ファイルに含まれないアラートルールは削除されます。この操作は元に戻せません。',
    )
  })
})
