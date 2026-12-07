import type { ConfirmOptions } from '../../../components/ConfirmDialog'

/** 取り込みで「ファイルに含まれない項目を削除」がオンのときの確認の文言。 */
export type DestructiveImportConfirmMessages = {
  /** 確認の見出し（例: 「スコアルールの取り込み」） */
  readonly title: string
  /** 既存の項目の呼び名（例: 「スコアルール」） */
  readonly items: string
  /** 削除される項目（例: 「ファイルに含まれないイベント種別のスコアルール」） */
  readonly notInFile: string
}

export const ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'アラートルールの取り込み',
  items: 'アラートルール',
  notInFile: 'ファイルに含まれないアラートルール',
}

export const SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES: DestructiveImportConfirmMessages = {
  title: 'スコアルールの取り込み',
  items: 'スコアルール',
  notInFile: 'ファイルに含まれないイベント種別のスコアルール',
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
          <p>{messages.notInFile}は削除されます。この操作は元に戻せません。</p>
        </>
      ),
    confirmLabel: '取り込む',
    danger: true,
  }
}
