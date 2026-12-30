import { ApiError, validationIssues } from '../../api'
import type { InventoryHost, LogHost, LogHostLinkStatus } from '../../api/schemas/logHosts'
import { errorText } from './setupError'

/** 名前だけでは、同じ名前のホストを見分けられない。 */
export const hostText = (host: InventoryHost) => `${host.host_name}（${host.host_moid}）`

const MATCH_LABELS: Record<LogHost['candidates'][number]['match'], string> = {
  inventory_host: '収集の設定で選んだホスト',
  name: '名前が一致',
  short_name: '短い名前だけ一致。確認が必要',
}

export const candidateText = (host: LogHost['candidates'][number]) => `${hostText(host)} — ${MATCH_LABELS[host.match]}`

export const UNCHECKED_NOTE = '収集の設定を読めないため、接続先の重なりと、vCenter のログでないことを確かめきれていません。'
export const PAST_LOGS_NOTE = 'タイムラインと平常との比較では、過去のログの表示も変わります。'

const HIDDEN_NOTE = 'この間、ホストで絞ったタイムラインに、この表記のログは出ません。'
const AMBIGUOUS_TEXT = '収集の設定に、同じ表記でポートの違う接続先が 2 つ以上あります。どのホストのログかを見分けられないため、'
const AMBIGUOUS_FIX = '収集の設定で、接続先の表記を分けるか、片方を外してください。'

type StatusText = { label: string; tone?: 'caution' | 'danger'; text: string }

/** 状態ごとの、起きていることと、すること。 */
const STATUS_TEXT: Record<LogHostLinkStatus, StatusText> = {
  ok: { label: '使用中', text: 'この表記のログを、結んだホストのログとして使っています。' },
  unverified: {
    label: '使用中（未確認あり）', tone: 'caution',
    text: `この表記のログを、結んだホストのログとして使っています。ただし、${UNCHECKED_NOTE}読めない設定を直してください。`,
  },
  host_missing: {
    label: 'ホストが見つからない', tone: 'caution',
    text: '結んだホストが、インベントリにありません。消える前のログを見られるように、対応は使い続けています。'
      + '別のホストになったのなら付け替え、要らなければ外してください。',
  },
  instance_changed: {
    label: '確かめ直しが必要', tone: 'danger',
    text: `対応を付けた後に vCenter が作り直され、同じ moid が別のホストを指すことがあります。${HIDDEN_NOTE}`
      + '結ぶ相手を確かめて、付け替えてください。同じホストでも、付け直すと使えるようになります。',
  },
  ambiguous: {
    label: '接続先が重複', tone: 'danger',
    text: `${AMBIGUOUS_TEXT}対応を使っていません。${HIDDEN_NOTE}${AMBIGUOUS_FIX}`
      + '片方を外すと対応をまた使い、外したほうの過去のログも、結んだホストのログとして扱います。',
  },
  vcenter_log: {
    label: 'vCenter のログ', tone: 'danger',
    text: `対応を付けた後に、この表記が vCenter のログのものになったため、対応を使っていません。${HIDDEN_NOTE}対応を外してください。`,
  },
}

export function statusText(row: LogHost, inventorySynced: boolean): StatusText {
  if (row.link_status === null) {
    return row.ambiguous
      ? { label: '接続先が重複', tone: 'danger', text: `${AMBIGUOUS_TEXT}対応を付けられません。${AMBIGUOUS_FIX}`
        + '片方を外してから対応を付けると、外したほうの過去のログも、結んだホストのログとして扱います。' }
      : { label: '対応なし', text: '' }
  }
  if (row.link_status === 'host_missing' && !inventorySynced) {
    return {
      label: '使用中（未確認あり）', tone: 'caution',
      text: 'インベントリがまだ同期されていないため、結んだホストがあるかを確かめられません。対応は使い続けています。同期が終わってから、一覧を読み直してください。',
    }
  }
  return STATUS_TEXT[row.link_status]
}

const CHANGED_CODES = ['log_host_link_stale', 'log_host_link_exists', 'log_host_link_not_found']

/** 対応を変えられなかった理由。一覧は、失敗のあとにいつも読み直す。 */
export function changeErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.errorCode && CHANGED_CODES.includes(error.errorCode)) {
      return 'ほかの操作で対応が変わっていました。今の対応を確かめてから、必要ならやり直してください。'
    }
    // 制御文字や長すぎる表記は、設定の接続先として一覧に出ても、対応を付けられない。
    const reasons = validationIssues(error.detail).filter(({ field }) => field === 'host').map(({ message }) => message)
    if (reasons.length) {
      return `この表記には対応を付けられません（${reasons.join('、')}）。収集の設定で、接続先の表記を直してください。`
    }
  }
  return errorText(error)
}
