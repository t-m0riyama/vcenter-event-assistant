import { useState } from 'react'

import { getInventoryImpact } from '../../api/inventory'
import type { InventoryImpactResponse } from '../../api/schemas'
import { ImpactGroupList, type ImpactStatusMessages } from '../../components/ImpactGroupList'
import { ListState } from '../../components/ListState'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { entityDetailHash } from '../../routing/entityHash'
import type { EntitySectionProps } from './entitySections'
import { useEntitySectionLoad } from './useEntitySectionLoad'

/** 消えた対象の関係（計画書 6.5）。影響範囲は今の時点では空になるので読まない。 */
export const REMOVED_RELATIONS_NOTE =
  '現在の関係はありません（この対象は今の一覧にありません）。消える前の関係は、タイムラインの影響範囲で、時点に「期間の始まり」を選ぶと見られます。'
/** クラスタとネットワークの VM は 1 区分の上限（200 件）を超えやすい（計画書 6.5）。 */
export const VM_OVERFLOW_NOTE = 'すべての VM は、関係するホストの詳細画面で見られます。'

/**
 * 時点を渡さずに今の関係を読むので、タイムラインの「この時点の前後は…」ではなく、時点に触れない文言にする。
 * 今の関係では、見えていない対象（``absent_at_time``）は見出しの ``removed_at`` で先に分けるので、ここでは古い記録だけ。
 */
const CURRENT_STATUS_MESSAGES: ImpactStatusMessages = {
  // 見出しの「構成の記録が古くなっています（最後の同期: …）」と同じ欄（last_success_at）と言葉にそろえる
  stale: ({ last_success_at: last }, timeZone) => last
    ? `構成の記録が古いため、最後の同期（${formatIsoInTimeZone(last, timeZone)}）の後の関係の変化は反映していません。`
    : '構成の記録が古いため、その後の関係の変化は反映していません。',
}

/**
 * 対象の詳細画面の「関係する対象」の区画（計画書 6.5、Issue #553 の PR F）。
 *
 * - 影響範囲（``GET /api/inventory/impact``）を、時点を渡さずに今の関係で読む（見出しの状態の判定と同じ）。
 * - 区分の表示はタイムラインと同じ ``ImpactGroupList`` に任せ、ここは項目をその対象の詳細画面へのリンクにするだけ。
 *   応答の形（区分の種類や状態）に依る処理は持たない。
 * - 消えた対象（見出しの ``removed_at`` がある）は読まず、消えた時刻の前後のタイムラインへのリンクを出す。
 * - パネルが期間を進めたら、前の結果を残したまま読み直す。
 */
export function EntityRelationSection({ vcenterId, moid, kind, range, refreshRevision, active, removedAt }: EntitySectionProps) {
  const { timeZone } = useTimeZone()
  const reads = active && !removedAt
  const key = JSON.stringify([vcenterId, moid])
  const [state, setState] = useState<{ key: string; data: InventoryImpactResponse } | null>(null)
  const list = useEntitySectionLoad<InventoryImpactResponse>(
    reads ? { key, fetch: (signal) => getInventoryImpact({ vcenter_id: vcenterId, entity_moid: moid }, signal) } : null,
    { onData: (data) => setState({ key, data }), onClear: () => setState(null) },
    { refreshRevision },
  )

  if (removedAt) {
    return (
      <div className="entity-relations">
        <p className="hint">{REMOVED_RELATIONS_NOTE}</p>
        <p>
          <TimelineLink at={removedAt} vcenterId={vcenterId} entityMoid={moid} ariaLabel="消えた時刻の前後をタイムラインで開く">
            消えた時刻の前後をタイムラインで開く
          </TimelineLink>
        </p>
      </div>
    )
  }

  const data = state?.key === key ? state.data : null
  return (
    <div className="entity-relations">
      <ListState
        list={list}
        noun="関係する対象"
        hasRows={data !== null}
        timeZone={timeZone}
        retryLabel="関係する対象を再試行"
        empty="関係する対象はありません。"
      >
        {data && (
          <ImpactGroupList
            impact={data}
            timeZone={timeZone}
            vmOverflowNote={kind === 'cluster' || kind === 'network' ? VM_OVERFLOW_NOTE : undefined}
            statusMessages={CURRENT_STATUS_MESSAGES}
            renderItem={(item) => (
              <a className="entity-relations__link" href={entityDetailHash({ vcenterId, moid: item.moid, range })}>
                {item.name}
              </a>
            )}
          />
        )}
      </ListState>
    </div>
  )
}
