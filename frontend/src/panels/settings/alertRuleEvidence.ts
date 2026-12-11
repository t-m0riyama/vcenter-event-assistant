import type { AlertRuleRow, AppConfig } from '../../api/schemas'

/** 発火時の材料（Issue #577）の設定。`/api/config` の `alert_evidence`。古いサーバーや読み込み前は null。 */
export type AlertEvidenceSettings = NonNullable<AppConfig['alert_evidence']>

/** 全体の上限が 0（`ALERT_EVIDENCE_MAX_PER_DAY=0`）で、チェックがあっても材料を保存しないか。 */
export function evidenceStopped(settings: AlertEvidenceSettings | null | undefined): boolean {
  return settings?.max_per_day === 0
}

export const EVIDENCE_STOPPED_TEXT =
  'サーバーの設定（ALERT_EVIDENCE_MAX_PER_DAY=0）で、発火時の材料の保存はすべて止まっています。チェックを入れたルールでも保存しません。'

/** 何を保存するかの説明。数はサーバーの設定から入れる（読めないときは数を書かない）。 */
export function evidenceHint(
  settings: AlertEvidenceSettings | null | undefined,
  ruleType: AlertRuleRow['rule_type'],
): string {
  const window = settings
    ? `発火の ${settings.before_hours} 時間前から ${settings.after_minutes} 分後まで`
    : '発火の前後'
  const what = ruleType === 'event_score'
    ? `イベントスコアのルールでは、${window}のタイムラインだけを保存します（対象で絞らず、すべての vCenter の分です）。実行中のタスクや対象の状態は保存しませんが、発火ごとに 1 日の上限を 1 件使います。`
    : `発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で${window}のタイムラインを保存します。`
  const kept = !settings
    ? '保存したものは、タイムラインのスナップショットと同じ期間残り、インシデントに紐付けたものは消えません。'
    : settings.retention_days === 0
      ? '保存したものは、保持期間で削除しません。'
      : `保存したものは ${settings.retention_days} 日で消え、インシデントに紐付けたものは残ります。`
  // 止まっているときは「24 時間に 0 件まで」とは書かず、最後に止まっていることだけを書く。
  const limits = evidenceStopped(settings)
    ? ''
    : settings
    ? `保存は全体で 24 時間に ${settings.max_per_day} 件まで、同じルールと対象で 24 時間に ${settings.max_per_key_per_day} 件までです（超えた発火は保存しません）。`
    : '保存する件数には、全体と、同じルールと対象ごとの上限があります。'
  const stopped = evidenceStopped(settings) ? ` ${EVIDENCE_STOPPED_TEXT}` : ''
  return `${what}${kept}${limits}保存したものはチャット（LLM）には渡しません。${stopped}`
}

/** 読み込みで材料の保存が切り替わったルールの数を、1 文にする（切り替わらなければ null）。 */
export function importEvidenceNote(enabled: number, disabled: number): string | null {
  if (enabled === 0 && disabled === 0) return null
  const parts = [
    enabled > 0 ? `${enabled} 件のルールで入りました` : null,
    disabled > 0 ? `${disabled} 件のルールで外れました` : null,
  ].filter((part): part is string => part !== null)
  // ファイルに設定の無いルールは、保存しない設定になる（読み込みはファイルのとおりに置き換える）。
  const tail = disabled > 0 ? '（ファイルで true になっていないルールは、保存しない設定になります）' : ''
  return `読み込みで、発火の時点の材料の保存が ${parts.join('、')}${tail}。`
}
