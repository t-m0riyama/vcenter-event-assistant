import type { EntityStatesResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import type { ListLoad } from '../../hooks/useListLoad'
import {
  carriedOverElementsNote, formatConfiguredLink, formatLinkSpeed, formatStateValue, PNIC_UNVERIFIED_NOTE, pnicLinkState,
  pnicMarks, pnicNotice,
} from './entityStates'

const TITLE = '物理 NIC のリンク'
/** API は文字の順（vmnic1・vmnic10・vmnic2）で返すので、数字の順に並べ直す。 */
const byDevice = new Intl.Collator('en', { numeric: true })

/**
 * ホストの物理 NIC のリンク（``host.pnic``。Issue #567 の計画書 2.5）。既定で無効。無効・まだ読めていない・最後の読み取りの
 * 失敗・このホストだけ読めていない・前回の値を、「リンクなし」や「NIC が無い」と読めないように分けて書く。
 */
export function EntityPnicTable({ list, data, baseStatus, timeZone }: {
  list: ListLoad
  data: EntityStatesResponse | null
  /** VM とホストの状態の収集の記録（無効の理由を書き分ける） */
  baseStatus: EntityStatesResponse['status'] | undefined
  timeZone: string
}) {
  // 無効のときは、保存してある前の値も出さない（計画書 2.5）
  const recorded = data?.status === 'ok'
  const notice = data && pnicNotice(data, baseStatus, timeZone)
  const items = recorded ? [...data.items].sort((a, b) => byDevice.compare(a.element, b.element)) : []
  const carriedNote = carriedOverElementsNote(items, timeZone)
  const count = (state: ReturnType<typeof pnicLinkState>) => items.filter((item) => pnicLinkState(item.value) === state).length
  const breakdown = [['リンクあり', count('up')], ['リンクなし', count('down')], ['不明', count(null)]] as const
  return (
    <section className="entity-states__element" aria-label={TITLE}>
      <ListState list={list} noun={TITLE} hasRows={data !== null} timeZone={timeZone} retryLabel={`${TITLE}を再試行`} empty="">
        {notice && <p className="hint">{notice}</p>}
        {recorded && items.length === 0 && <p className="hint">このホストの物理 NIC は読めていません。NIC が無いという意味ではありません。</p>}
        {items.length > 0 && (
          <>
            <p className="hint">{PNIC_UNVERIFIED_NOTE}</p>
            <p className="entity-states__count">
              {`物理 NIC: ${items.length} 件（${breakdown.filter(([, n]) => n > 0).map(([label, n]) => `${label} ${n}`).join('・')}）`}
            </p>
            {carriedNote && <p className="hint entity-states__carried">{carriedNote}</p>}
            <div className="table-scroll">
              <table className="table entity-states__table" aria-label={TITLE}>
                <thead><tr><th>装置名</th><th>今のリンク</th><th>設定</th><th>最大の速度</th></tr></thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.element}>
                      <th scope="row" className="entity-states__device">
                        {item.element}
                        {item.carried_over && <span className="hint entity-states__carried">前回の値</span>}
                      </th>
                      <td className="entity-states__link">
                        {pnicMarks(item.value).map((mark) => <span key={mark} className="badge badge--warning">{mark}</span>)}
                        {/* 時刻を含まない値なので、期限の計算に使う今の時刻は要らない */}
                        {formatStateValue(item.key, item.value, timeZone, 0)}
                      </td>
                      <td className="entity-states__link">{formatConfiguredLink(item.value)}</td>
                      <td className="entity-states__link">{formatLinkSpeed((item.value as Record<string, unknown> | null)?.max_speed_mb)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </ListState>
    </section>
  )
}
