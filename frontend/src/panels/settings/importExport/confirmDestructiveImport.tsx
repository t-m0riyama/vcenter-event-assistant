import type { ConfirmOptions } from '../../../components/ConfirmDialog'

/** 取り込みで「ファイルに含まれない項目を削除」がオンのときの確認の文言。 */
export type DestructiveImportConfirmMessages = {
  /** 確認の見出し（例: 「スコアルールの取り込み」） */
  readonly title: string
  /** 既存の項目の呼び名（例: 「スコアルール」） */
  readonly items: string
  /** 削除される項目（例: 「ファイルに含まれないイベント種別のスコアルール」） */
  readonly notInFile: string
  /** 削除される項目と一緒に失われるもの・残るもの（任意） */
  readonly alsoLost?: string
}

export const ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'アラートルールの取り込み',
  items: 'アラートルール',
  notInFile: 'ファイルに含まれないアラートルール',
  alsoLost:
    '削除されるルールで発火中のアラート、通知履歴、待機中の通知も削除されます。インシデントに紐付けたアラートは残ります。',
}

export const SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'スコアルールの取り込み',
  items: 'スコアルール',
  notInFile: 'ファイルに含まれないイベント種別のスコアルール',
  alsoLost: '削除される種別の既存イベントのスコアは、ルールなしのベースに戻ります。',
}

export const EVENT_TYPE_GUIDES_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'イベント種別ガイドの取り込み',
  items: 'イベント種別ガイド',
  notInFile: 'ファイルに含まれないイベント種別のガイド',
}

export const CHAT_SAMPLE_PROMPTS_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'サンプルの質問の取り込み',
  items: 'サンプル',
  notInFile: 'ファイルに含まれない id のサンプル',
}

/**
 * サーバーは、空のファイルで「ファイルに含まれない項目を削除」をオンにした取り込み（全件の削除）を断る。
 * 送る前に、この文言で知らせる。
 */
export function emptyDestructiveImportError(fileName: string, messages: DestructiveImportConfirmMessages): string {
  return `ファイル「${fileName}」には${messages.items}が含まれていません。空のファイルでは、ファイルに含まれない項目を削除するオプションは使えません。オプションをオフにするか、${messages.items}を含むファイルを選んでください。`
}

/**
 * 「ファイルに含まれない項目を削除」がオンのときの確認（アプリの確認ダイアログに渡す）。
 * オフのときは確認しないので null。
 */
export function destructiveImportConfirmOptions(
  deleteNotInImport: boolean,
  itemCount: number,
  fileName: string,
  messages: DestructiveImportConfirmMessages,
): ConfirmOptions | null {
  if (!deleteNotInImport) return null
  return {
    title: messages.title,
    message:
      itemCount === 0 ? (
        <>
          <p>ファイル「{fileName}」には{messages.items}が含まれていません。</p>
          <p>取り込むと、既存の{messages.items}がすべて削除されます。この操作は元に戻せません。</p>
        </>
      ) : (
        <>
          <p>ファイル「{fileName}」の {itemCount} 件を取り込みますか？</p>
          <p>
            {messages.notInFile}は削除されます。{messages.alsoLost}この操作は元に戻せません。
          </p>
        </>
      ),
    confirmLabel: '取り込む',
    danger: true,
  }
}
