/**
 * @vitest-environment happy-dom
 */
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES,
  CHAT_SAMPLE_PROMPTS_DESTRUCTIVE_IMPORT_MESSAGES,
  destructiveImportConfirmOptions,
  emptyDestructiveImportError,
  SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES,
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
    // サーバーを通さないチャットのサンプルだけが、空のファイルで全件を消せる
    const options = destructiveImportConfirmOptions(true, 0, 'empty.json', CHAT_SAMPLE_PROMPTS_DESTRUCTIVE_IMPORT_MESSAGES)
    expect(options).toMatchObject({ title: 'サンプルの質問の取り込み', confirmLabel: '取り込む', danger: true })
    expect(messageText(options)).toBe(
      'ファイル「empty.json」にはサンプルが含まれていません。' +
        '取り込むと、既存のサンプルがすべて削除されます。この操作は元に戻せません。',
    )
  })

  it('項目があるファイルなら、件数と、ファイルに含まれない項目が削除されることを確かめる', () => {
    const options = destructiveImportConfirmOptions(true, 3, 'rules.json', ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES)
    expect(messageText(options)).toBe(
      'ファイル「rules.json」の 3 件を取り込みますか？' +
        'ファイルに含まれないアラートルールは削除されます。' +
        '削除されるルールで発火中のアラート、通知履歴、待機中の通知も削除されます。インシデントに紐付けたアラートは残ります。' +
        'この操作は元に戻せません。',
    )
  })

  it('スコアルールは、削除される種別のスコアがベースに戻ることも示す', () => {
    const options = destructiveImportConfirmOptions(true, 2, 'rules.json', SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES)
    expect(messageText(options)).toContain('削除される種別の既存イベントのスコアは、ルールなしのベースに戻ります。この操作は元に戻せません。')
  })

  it('空のファイルでの全件の削除は、サーバーが断るので送る前に知らせる文言にする', () => {
    expect(emptyDestructiveImportError('empty.json', SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES)).toBe(
      'ファイル「empty.json」にはスコアルールが含まれていません。空のファイルでは、ファイルに含まれない項目を削除するオプションは使えません。' +
        'オプションをオフにするか、スコアルールを含むファイルを選んでください。',
    )
  })
})
