import { useCallback, useEffect, useId, useState } from 'react'

import { getEntityAlerts } from '../../api/entities'
import type { EntityAlertsResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { AlarmHistory } from '../alarms/AlarmHistory'
import { alertConditionText, STATE_RULE_TYPE_LABEL } from '../../alerts/stateConditions'
import { CurrentAlarms } from '../alarms/AlarmPanels'
import { LEVEL_BADGE_CLASS, LEVEL_LABELS } from '../timeline/timelineLabels'
import type { EntitySectionProps } from './entitySections'
import { useEntitySectionLoad } from './useEntitySectionLoad'

const RULE_TYPE_LABELS: Record<string, string> = {
  metric_threshold: '指標のしきい値',
  event_pattern: '障害パターン',
  // 対象ごとに発火する設定（Issue #576）の行だけが、対象の画面に出る
  event_score: 'イベントスコア',
  entity_state: STATE_RULE_TYPE_LABEL,
}

/** クラスタとネットワークには指標が無い（計画書 4.0）。区画が空でも収集の不具合と読み違えないよう添える */
export const NO_METRIC_ALERTS_NOTE = 'クラスタとネットワークには指標が無いため、指標のしきい値のアラートは出ません（障害パターンのアラートは出ます）。'

/**
 * 対象の発火中のアラート（`GET /api/entities/alerts`）。自分の時計は持たず、パネルが期間を決め直したとき
 * （``refreshRevision``）に表示を残したまま取り直す。
 */
function FiringAlerts({ vcenterId, moid, active, refreshRevision, onCount }: {
  vcenterId: string
  moid: string
  active: boolean
  refreshRevision: number
  onCount?: (count: number | null, stale: boolean) => void
}) {
  const { timeZone } = useTimeZone()
  const titleId = useId()
  const key = JSON.stringify([vcenterId, moid])
  const [state, setState] = useState<{ key: string; data: EntityAlertsResponse } | null>(null)
  // パネルが期間を決め直したら、表示を残したまま取り直す（同じ条件の取得が進行中なら合流する）
  const list = useEntitySectionLoad<EntityAlertsResponse>(
    active ? { key, fetch: (signal) => getEntityAlerts({ vcenter_id: vcenterId, entity_moid: moid }, signal) } : null,
    {
      onData: (data) => setState({ key, data }),
      onClear: () => setState(null),
    },
    { refreshRevision, force: false },
  )

  const data = state?.key === key ? state.data : null
  const count = data ? data.items.length : null
  const stale = data !== null && list.status === 'error'
  useEffect(() => {
    onCount?.(count, stale)
  }, [onCount, count, stale])

  return (
    <section className="entity-alarms__alerts" aria-labelledby={titleId}>
      <h4 id={titleId} className="entity-alarms__subtitle">発火中のアラート</h4>
      <ListState
        list={list}
        noun="発火中のアラート"
        hasRows={data !== null && data.items.length > 0}
        timeZone={timeZone}
        retryLabel="発火中のアラートを再試行"
        empty={data && data.enabled_rule_count === 0
          ? '有効なアラートルールが無いため、確かめていません。'
          : `有効なルール ${data?.enabled_rule_count ?? 0} 件で、発火中のアラートはありません。`}
      >
        {data && (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr><th>重大度</th><th>ルール</th><th>種類</th><th>発火</th><th>操作</th></tr>
              </thead>
              <tbody>
                {data.items.map((alert) => (
                  <tr key={`${alert.rule_id}:${alert.context_key}`}>
                    <td><span className={LEVEL_BADGE_CLASS[alert.alert_level]}>{LEVEL_LABELS[alert.alert_level]}</span></td>
                    <td>{alert.rule_name}</td>
                    <td>
                      {RULE_TYPE_LABELS[alert.rule_type] ?? alert.rule_type}
                      {alert.condition && <div className="hint entity-alarms__condition">{alertConditionText(alert)}</div>}
                    </td>
                    <td>{formatIsoInTimeZone(alert.fired_at, timeZone)}</td>
                    <td>
                      <TimelineLink
                        at={alert.fired_at}
                        vcenterId={vcenterId}
                        entityMoid={moid}
                        ariaLabel={`${alert.rule_name}（${formatIsoInTimeZone(alert.fired_at, timeZone)} 発火）の前後をタイムラインで開く`}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </ListState>
    </section>
  )
}

/**
 * 対象の詳細画面の「アラームとアラート」の区画（計画書 6.1、Issue #553 の PR C）。
 *
 * - 現在のアラーム: 既存の ``CurrentAlarms``（対象の moid で絞る。行からタイムラインを開く）。
 * - 発火中のアラート: ``GET /api/entities/alerts``。
 * - 期間のアラームの区間: 既存の ``AlarmHistory``（期間はパネルが決める。期間が進む間も前の行を残す）。
 * - 自動更新はパネルが期間と一緒に進める（``useEntityPeriod``。8.2）。3 つとも自分の時計は持たず、全区画が同じ窓を読む。
 */
export function EntityAlarmSection({ vcenterId, moid, kind, period, refreshRevision, active, reportCount }: EntitySectionProps) {
  const onAlarmCount = useCallback((count: number | null, stale: boolean) => reportCount?.('alarms', count, stale), [reportCount])
  const onAlertCount = useCallback((count: number | null, stale: boolean) => reportCount?.('alerts', count, stale), [reportCount])
  return (
    <div className="entity-alarms">
      {(kind === 'cluster' || kind === 'network') && <p className="hint">{NO_METRIC_ALERTS_NOTE}</p>}
      <CurrentAlarms
        vcenterId={vcenterId}
        entityMoid={moid}
        active={active}
        refreshRevision={refreshRevision}
        autoRefresh={false}
        timelineLinks
        onCurrentRedCount={onAlarmCount}
      />
      <FiringAlerts vcenterId={vcenterId} moid={moid} active={active} refreshRevision={refreshRevision} onCount={onAlertCount} />
      <AlarmHistory vcenterId={vcenterId} entityMoid={moid} period={period} active={active} keepRowsWhilePeriodAdvances autoRefresh={false} />
    </div>
  )
}
