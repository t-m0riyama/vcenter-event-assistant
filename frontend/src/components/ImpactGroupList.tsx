import type { ReactNode } from 'react'

import type { InventoryImpactResponse } from '../api/schemas'
import { formatIsoInTimeZone } from '../datetime/formatIsoInTimeZone'
import './ImpactGroupList.css'

const relationLabels = {
  cluster: 'クラスタ',
  hosts: 'ホスト',
  vms: 'VM',
  datastores: 'データストア',
  networks: 'ネットワーク',
} satisfies Record<InventoryImpactResponse['groups'][number]['relation'], string>

/** 区分の項目がこの数を超えたら、区分を折りたたむ（``extraGroups`` に渡す区分も同じ数で折りたたむ）。 */
export const INLINE_ITEM_LIMIT = 5

type ImpactStatus = InventoryImpactResponse['status']

/**
 * 記録の状態ごとの説明を呼ぶ側で差し替える。渡さない状態は既定の文言（タイムラインの「この時点の…」）を使う。
 * 時点を渡さずに今の関係を読む詳細画面は、時点に触れない文言を渡す。
 */
export type ImpactStatusMessages = Partial<Record<ImpactStatus, (impact: InventoryImpactResponse, timeZone: string) => ReactNode>>

/** 区分の項目のうち、項目の描き方（``renderItem``）に渡すもの。 */
export type ImpactGroupItem = { readonly moid: string; readonly name: string }

function statusMessage(impact: InventoryImpactResponse, timeZone: string) {
  const { status, recorded_since: since, observed_before: before, observed_after: after } = impact
  const previous = before ? formatIsoInTimeZone(before, timeZone) : '直前の観測なし'
  const next = after ? formatIsoInTimeZone(after, timeZone) : '直後の観測なし'
  switch (status) {
    case 'ok':
      return null
    case 'not_recorded':
      return since
        ? `この時点の関係は記録されていません（記録は ${formatIsoInTimeZone(since, timeZone)} から）。`
        : <>まだ関係を収集していません。<a href="#/settings/vcenters">設定の vCenter 一覧</a>で収集状態を確認できます。</>
    case 'unknown_target':
      return 'この対象の関係の記録がありません。'
    case 'unsupported_type':
      return 'この種類の対象の影響範囲は出せません。'
    case 'absent_at_time':
      return `この時点の観測では、この対象は見えていませんでした（直前: ${previous}、直後: ${next}）。`
    case 'stale':
      return before && after
        ? `この時点の前後は ${previous} と ${next} に観測しています。その間の変化は反映していません。`
        : `この時点の前後の観測（${previous}・${next}）。その間の変化は反映していません。`
  }
}

/**
 * 影響範囲の応答（``GET /api/inventory/impact``）の記録の状態の説明と、関係の区分の一覧。
 *
 * タイムラインの「影響範囲」と対象の詳細画面の「関係する対象」で使う（Issue #553 の PR F で切り出した）。
 * 応答の形（区分の種類、状態、消えた印、上限を超えた残りの数）に依る処理はここに置き、使う側は項目の描き方
 * （タイムラインは「〜で絞る」ボタン、詳細画面はその対象の詳細画面へのリンク）だけを渡す。
 */
export function ImpactGroupList({ impact, timeZone, renderItem, vmOverflowNote, extraGroups, statusMessages }: {
  impact: InventoryImpactResponse
  timeZone: string
  renderItem: (item: ImpactGroupItem) => ReactNode
  /** VM の区分が上限を超えて「ほか N 件」を出すとき、その後に添える文（クラスタ・ネットワークの詳細画面）。 */
  vmOverflowNote?: string
  /**
   * 区分の後に、同じグリッドの中で最後に描く子（応答の ``groups`` とは別の欄で返る区分。PR #634 の LUN など）。
   * 区分が 0 件でもこれがあればグリッドを出す。
   */
  extraGroups?: ReactNode
  /** 記録の状態の説明の差し替え（{@link ImpactStatusMessages}）。 */
  statusMessages?: ImpactStatusMessages
}) {
  const override = statusMessages?.[impact.status]
  const message = override ? override(impact, timeZone) : statusMessage(impact, timeZone)
  const hasExtra = extraGroups !== undefined && extraGroups !== null && extraGroups !== false
  return (
    <>
      {message && <p className="timeline-impact__notice impact-groups__notice" role="note">{message}</p>}
      {(impact.groups.length > 0 || hasExtra) && (
        <div className="timeline-impact__groups impact-groups">
          {impact.groups.map(({ relation, items, total }) => {
            const title = `${relationLabels[relation]}（${total} 件）`
            const rest = total - items.length
            const list = total > 0 && (
              <ul>
                {items.map((item) => (
                  <li key={item.moid}>
                    {renderItem(item)}
                    {item.removed && <span>（現在は見えない）</span>}
                  </li>
                ))}
                {rest > 0 && <li>ほか {rest} 件</li>}
                {rest > 0 && relation === 'vms' && vmOverflowNote && <li className="hint">{vmOverflowNote}</li>}
              </ul>
            )
            return items.length > INLINE_ITEM_LIMIT ? (
              <details key={relation} className="timeline-impact__group impact-groups__group">
                <summary><h4>{title}</h4></summary>
                {list}
              </details>
            ) : (
              <div key={relation} className="timeline-impact__group impact-groups__group">
                <h4>{title}</h4>
                {list}
              </div>
            )
          })}
          {extraGroups}
        </div>
      )}
    </>
  )
}
