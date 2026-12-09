import { useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'

import { getEntityAlerts } from '../../api/entities'
import type { EntityAlertsResponse } from '../../api/schemas'
import { ListState } from '../../components/ListState'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { useListLoad } from '../../hooks/useListLoad'
import { usePageVisible } from '../../hooks/usePageVisible'
import { AutoRefreshPreferencesContext } from '../../preferences/autoRefreshPreferencesContext'
import { TIMELINE_ROLLING_PRESETS } from '../../routing/timelineHash'
import { AlarmHistory } from '../alarms/AlarmHistory'
import { CurrentAlarms } from '../alarms/AlarmPanels'
import { LEVEL_BADGE_CLASS, LEVEL_LABELS } from '../timeline/timelineLabels'
import type { EntitySectionProps } from './entitySections'

const RULE_TYPE_LABELS: Record<string, string> = {
  metric_threshold: '指標のしきい値',
  event_pattern: '障害パターン',
}

/** クラスタとネットワークには指標が無い（計画書 4.0）。区画が空でも収集の不具合と読み違えないよう添える */
export const NO_METRIC_ALERTS_NOTE = 'クラスタとネットワークには指標が無いため、指標のしきい値のアラートは出ません（障害パターンのアラートは出ます）。'

/** 区画の期間（開いたとき・期間を変えたときの時刻から、直近の range）。 */
function periodOf(range: EntitySectionProps['range']): { from: string; to: string } {
  const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.key === range) ?? TIMELINE_ROLLING_PRESETS[2]
  const to = Date.now()
  return { from: new Date(to - preset.durationMs).toISOString(), to: new Date(to).toISOString() }
}

/** 対象の発火中のアラート（`GET /api/entities/alerts`）。自動更新は表示を残したまま取り直す。 */
function FiringAlerts({ vcenterId, moid, active, onCount }: {
  vcenterId: string
  moid: string
  active: boolean
  onCount?: (count: number | null) => void
}) {
  const { timeZone } = useTimeZone()
  const titleId = useId()
  // アラームの区画（useAlarmRequest）と同じく、設定が無ければ既定（有効・5 分）で動く
  const preferences = useContext(AutoRefreshPreferencesContext)
  const autoRefreshEnabled = preferences?.autoRefreshEnabled ?? true
  const autoRefreshIntervalMinutes = preferences?.autoRefreshIntervalMinutes ?? 5
  const visible = usePageVisible()
  const intervalMs = autoRefreshIntervalMinutes * 60_000
  const key = JSON.stringify([vcenterId, moid])
  const [state, setState] = useState<{ key: string; data: EntityAlertsResponse } | null>(null)
  const list = useListLoad<EntityAlertsResponse>(
    active ? { key, fetch: (signal) => getEntityAlerts({ vcenter_id: vcenterId, entity_moid: moid }, signal) } : null,
    {
      onData: (data) => setState({ key, data }),
      onClear: () => setState(null),
    },
  )
  const listRef = useRef(list)
  useLayoutEffect(() => {
    listRef.current = list
  })
  const autoRefresh = useCallback(() => void listRef.current.load({ background: true }), [])
  useIntervalWhenEnabled(autoRefreshEnabled && active && visible, intervalMs, autoRefresh)
  // ページが見えるようになったとき、最後の取得から間隔を過ぎていれば 1 回だけ取り直す（アラームの区画と同じ）
  const wasVisible = useRef(visible)
  useEffect(() => {
    if (visible && !wasVisible.current && autoRefreshEnabled && active) {
      const fetchedAt = listRef.current.fetchedAt
      if (!fetchedAt || Date.now() - parseApiUtcInstantMs(fetchedAt) >= intervalMs) autoRefresh()
    }
    wasVisible.current = visible
  }, [visible, autoRefreshEnabled, active, intervalMs, autoRefresh])

  const data = state?.key === key ? state.data : null
  const count = data ? data.items.length : null
  useEffect(() => {
    onCount?.(count)
  }, [onCount, count])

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
                    <td>{RULE_TYPE_LABELS[alert.rule_type] ?? alert.rule_type}</td>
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
 * - 期間のアラームの区間: 既存の ``AlarmHistory``（期間は開いたとき・期間を変えたときに決める）。
 * - 自動更新は利用者の設定に従い、詳細画面のタブとページが隠れている間は止める（8.2）。
 */
export function EntityAlarmSection({ vcenterId, moid, kind, range, active, reportCount }: EntitySectionProps) {
  // 期間は区画を作ったときに決める（詳細画面は対象と期間が変わると区画を作り直す）
  const [period] = useState(() => periodOf(range))
  const onAlarmCount = useCallback((count: number | null) => reportCount?.('alarms', count), [reportCount])
  const onAlertCount = useCallback((count: number | null) => reportCount?.('alerts', count), [reportCount])
  return (
    <div className="entity-alarms">
      {(kind === 'cluster' || kind === 'network') && <p className="hint">{NO_METRIC_ALERTS_NOTE}</p>}
      <CurrentAlarms
        vcenterId={vcenterId}
        entityMoid={moid}
        active={active}
        timelineLinks
        onCurrentRedCount={onAlarmCount}
      />
      <FiringAlerts vcenterId={vcenterId} moid={moid} active={active} onCount={onAlertCount} />
      <AlarmHistory vcenterId={vcenterId} entityMoid={moid} period={period} active={active} />
    </div>
  )
}
