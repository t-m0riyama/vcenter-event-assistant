import type { AlertRuleRow, AppConfig } from '../../api/schemas'

/** 発火時の材料（Issue #577）の設定。`/api/config` の `alert_evidence`。古いサーバーや読み込み前は null。 */
export type AlertEvidenceSettings = NonNullable<AppConfig['alert_evidence']>

/** 全体の上限が 0（`ALERT_EVIDENCE_MAX_PER_DAY=0`）で、チェックがあっても材料を保存しないか。 */
export function evidenceStopped(settings: AlertEvidenceSettings | null | undefined): boolean {
  return settings?.max_per_day === 0
}

/** 全体の停止。止まるのは新しい発火の行だけで、集めている途中の行は最後まで集める（notification_outbox の `_evidence_rule`）。 */
export const EVIDENCE_STOPPED_TEXT =
  'サーバーの設定（ALERT_EVIDENCE_MAX_PER_DAY=0）で、発火時の材料の保存はすべて止まっています。'
  + 'チェックを入れたルールでも、新しい発火の材料は保存しません（集めている途中の材料は最後まで集めます）。'

/** チェックの下に常に出す 1 行。外に渡りうることは、畳んだ説明を開かなくても分かるようにする。 */
export const EVIDENCE_EXPORT_NOTE = 'LLM には渡しませんが、調査資料の出力には入ります。'

/**
 * 残る期間。行はスナップショットの保持（retention_days）で消え、中身は結果の保持（result_retention_days）で先に消える
 * （どちらもインシデントに紐付いたものは対象外。ingestion の purge_old_incident_timeline_snapshot(s|_results)）。
 * 紐付けはインシデントの削除（INCIDENT_RETENTION_DAYS を含む）で消えるので、「インシデントを消すまで」と書く。
 */
function keptText(settings: AlertEvidenceSettings | null | undefined): string {
  if (!settings) return '保存したものは、タイムラインのスナップショットと同じ期間残り、インシデントに紐付けたものはインシデントを消すまで残ります。'
  const rows = settings.retention_days
  const contents = settings.result_retention_days ?? 0
  // 中身の期間が行の期間より短いときだけ、中身の期間を書く（行が先に消えるなら、中身も一緒に消える）。
  if (contents > 0 && (rows === 0 || contents < rows)) {
    return rows === 0
      ? `保存したものの中身は ${contents} 日で消え、保存したことと状態だけが残ります（インシデントに紐付けたものは、インシデントを消すまで中身も残ります）。`
      : `保存したものの中身は ${contents} 日で消え、保存したことと状態も ${rows} 日で消えます（インシデントに紐付けたものは、インシデントを消すまで残ります）。`
  }
  return rows === 0
    ? '保存したものは、保持期間で削除しません。'
    : `保存したものは ${rows} 日で消え、インシデントに紐付けたものはインシデントを消すまで残ります。`
}

/**
 * 何を保存するかの説明。数はサーバーの設定から入れる（読めないときは数を書かない）。
 * `byEntity` は対象ごとのイベントスコアのルール（Issue #576）。対象を列に持つので、ほかの種類と同じ材料も集める。
 */
export function evidenceHint(
  settings: AlertEvidenceSettings | null | undefined,
  ruleType: AlertRuleRow['rule_type'],
  byEntity = false,
): string {
  const window = settings
    ? `発火の ${settings.before_hours} 時間前から ${settings.after_minutes} 分後まで`
    : '発火の前後'
  // 上限は直前の 24 時間で数える（incident_timeline_snapshot の add_alert_evidence_capture）。
  const what = ruleType === 'event_score' && byEntity
    ? `発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で${window}のタイムラインを、その対象に絞って保存します。対象の分からないイベントでは vCenter だけで絞り、対象の状態と影響範囲は保存しません。通知の上限か再通知の間隔のために知らせなかった発火の材料は、保存しません。`
    : ruleType === 'event_score'
    ? `イベントスコアのルールでは、${window}のタイムラインだけを保存します（対象で絞らず、すべての vCenter の分です）。実行中のタスクや対象の状態は保存しませんが、発火ごとに 24 時間の上限を 1 件使います。`
    : ruleType === 'entity_state'
    ? `発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で${window}のタイムラインを、その対象に絞って保存します。対象が vCenter のとき（vCenter の証明書など）は vCenter だけで絞り、対象の状態と影響範囲は保存しません。通知の上限のために知らせなかった発火の材料は、保存しません。`
    : ruleType === 'baseline_unusual'
    ? `発火の約 1 分後に、実行中のタスクなどをその時点の値で保存し、後で${window}のタイムラインを、その vCenter に絞って保存します（多かった種別では絞りません）。対象の状態と影響範囲は保存しません。通知の上限のために知らせなかった発火の材料は、保存しません。`
    : `発火の約 1 分後に、実行中のタスク・対象の状態・影響範囲などをその時点の値で保存し、後で${window}のタイムラインを保存します。`
  // 止まっているときは「24 時間に 0 件まで」とは書かず、最後に止まっていることだけを書く。
  const limits = evidenceStopped(settings)
    ? ''
    : settings
    ? `保存は全体で 24 時間に ${settings.max_per_day} 件まで、同じルールと対象で 24 時間に ${settings.max_per_key_per_day} 件までです（超えた発火は保存しません）。`
    : '保存する件数には、全体と、同じルールと対象ごとの上限があります。'
  const privacy = '保存したものはチャット（LLM）には渡しません。調査資料の出力（ZIP）には入ります。対象の名前や状態が含まれます。'
  const stopped = evidenceStopped(settings) ? EVIDENCE_STOPPED_TEXT : ''
  return `${what}${keptText(settings)}${limits}${privacy}${stopped}`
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
  const undo = disabled > 0 ? '戻すには、ルールの行を開いてチェックを入れ直し、保存します。' : ''
  return `読み込みで、発火の時点の材料の保存が ${parts.join('、')}${tail}。${undo}`
}
