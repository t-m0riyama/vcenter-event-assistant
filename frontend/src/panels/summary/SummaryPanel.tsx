import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './SummaryPanel.css'
import { AttentionSection } from './AttentionSection'
import { AlarmSummary } from '../alarms/AlarmPanels'
import { RunningTaskSummary } from '../alarms/RunningTasks'
import { apiGet } from '../../api'
import {
  parseSummary,
  type EventRow,
  type Summary,
  type SummaryHostMetricRow,
  type VCenter,
} from '../../api/schemas'
import { EventEntityCell } from '../../events/EventEntityCell'
import { vcenterNameLookup } from '../../events/vcenterNameLookup'
import { withDotBreaks } from '../../events/withDotBreaks'
import { ScoreBadge } from '../../components/badges'
import { Sparkline } from '../../components/Sparkline'
import { SymptomStartButton } from '../../components/SymptomStart'
import { TimelineLink } from '../../components/TimelineLink'
import { EventTypeGuideBody } from '../../events/EventTypeGuideBody'
import { shouldHighlightEventRowForAction } from '../../events/eventTypeGuideHighlight'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useAutoRefreshPreferences } from '../../preferences/useAutoRefreshPreferences'
import { useSummaryTopNotableMinScore } from '../../preferences/useSummaryTopNotableMinScore'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { asArray } from '../../utils/asArray'
import { toErrorMessage } from '../../utils/errors'
import { useAuth } from '../../auth/useAuth'
import { buildAppHash } from '../../routing/appHashRouting'

/** vCenter が 1 台も無いときの、次にすべき操作の案内（Issue #513）。登録できるのは admin だけ */
function NoVCentersGuide({ canRegister }: { canRegister: boolean }) {
  return (
    <section className="summary-empty-guide" aria-labelledby="summary-empty-guide-title">
      <h2 id="summary-empty-guide-title" className="summary-empty-guide__title">vCenter が登録されていません</h2>
      {canRegister ? (
        <>
          <p className="summary-empty-guide__text">
            イベント・ログ・メトリクスを集めるには、まず vCenter を登録してください。
          </p>
          <a className="btn btn--filled" href={buildAppHash('settings', 'vcenters')}>
            設定 › vCenter を開く
          </a>
        </>
      ) : (
        <p className="summary-empty-guide__text">
          vCenter を登録すると、イベント・ログ・メトリクスがここに表示されます。管理者に登録を依頼してください。
        </p>
      )}
    </section>
  )
}

/** ダッシュボード概要パネル（対処が必要なもの・統計・要注目イベント）。 */
export function SummaryPanel({ onError, active = true, onNavigate }: {
  onError: (e: string | null) => void
  active?: boolean
  /** 症状から調査を始めるときの画面の移り方（App の横断検索と同じ）。無ければハッシュを書き換える。 */
  onNavigate?: (hash: string) => void
}) {
  const { hasRole } = useAuth()
  const { topNotableMinScore } = useSummaryTopNotableMinScore()
  const { autoRefreshEnabled, autoRefreshIntervalMinutes } = useAutoRefreshPreferences()
  const [data, setData] = useState<Summary | null>(null)
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [vcenters, setVcenters] = useState<VCenter[]>([])
  /** vCenter の一覧を取り直した回数（タブに戻ったときに増やす） */
  const [vcentersRound, setVcentersRound] = useState(0)
  const vcenterNameOf = useMemo(() => vcenterNameLookup(vcenters), [vcenters])
  // 概要の本体の失敗を上の帯で知らせている間（自動更新の失敗で表示を残しているときも含む）
  const [bannerShown, setBannerShown] = useState(false)

  const load = useCallback(
    async (opts?: { silent?: boolean }) => {
      const silent = opts?.silent === true
      // 帯（onError）と bannerShown は、要求の冒頭では変えず、結果が出たときに変える。
      // 冒頭で消すと、本体も区画も失敗している間の自動更新のたびに、区画の alert が付いたり外れたりする
      if (!silent) {
        setLoadState('loading')
      }
      try {
        const q = new URLSearchParams({
          top_notable_min_score: String(topNotableMinScore),
        })
        const raw = await apiGet<unknown>(`/api/dashboard/summary?${q.toString()}`)
        setData(parseSummary(raw))
        setLoadState('ready')
        onError(null)
        setBannerShown(false)
      } catch (e) {
        if (!silent) {
          setData(null)
          setLoadState('error')
        }
        onError(toErrorMessage(e))
        setBannerShown(true)
      }
    },
    [onError, topNotableMinScore],
  )

  const intervalMs = useMemo(
    () => autoRefreshIntervalMinutes * 60_000,
    [autoRefreshIntervalMinutes],
  )

  const onAutoRefresh = useCallback(() => {
    void load({ silent: true })
  }, [load])

  useIntervalWhenEnabled(autoRefreshEnabled, intervalMs, onAutoRefresh)

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount fetch
    void load()
  }, [load])

  // パネルは隠れてもマウントされたまま。ほかのタブ（設定 › vCenter での登録など）から戻ったら読み直し、
  // 古い台数や「vCenter が登録されていません」の案内が残らないようにする
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- refetch when the tab is shown again
      void load({ silent: true })
      setVcentersRound((n) => n + 1)
    }
    wasActiveRef.current = active
  }, [active, load])

  // 要注意イベントの対象に添える vCenter 名（Issue #543）。マウント時とタブに戻ったときだけ取り、自動更新では取らない。
  // 概要の表示はこの応答を待たない。取れなくても概要は出し、名前だけを省く（帯も出さない）。
  // 取り直したら前の要求は取り消し、古い応答で新しい一覧を上書きしない
  useEffect(() => {
    const controller = new AbortController()
    apiGet<unknown>('/api/vcenters', controller.signal).then(
      (raw) => {
        if (!controller.signal.aborted) setVcenters(asArray<VCenter>(raw))
      },
      () => undefined,
    )
    return () => controller.abort()
  }, [vcentersRound])

  // 「対処が必要なもの」は区画ごとに取得するので、概要の本体の読み込み中・失敗でも先頭に出す（Issue #542）。
  // 分岐で位置や型が変わると作り直されて取り直すので、同じ位置に置き続ける
  return (
    <div className="panel">
      {loadState === 'ready' && data?.vcenter_count === 0 && <NoVCentersGuide canRegister={hasRole('admin')} />}
      <AttentionSection active={active} summaryFailed={bannerShown} vcenterNameOf={vcenterNameOf}
        headAction={<SymptomStartButton onNavigate={onNavigate} />} />
      {/* 本体の区切り。下の「現在のアラーム」などの h3 が「対処が必要なもの」（h2）の下に入らないようにする */}
      <h2 className="visually-hidden">統計と一覧</h2>
      {loadState === 'loading' ? (
        <div aria-busy="true" aria-label="概要を読み込み中">
          <div className="stats">
            <div className="skeleton skeleton--stat" />
            <div className="skeleton skeleton--stat" />
            <div className="skeleton skeleton--stat" />
          </div>
          <div className="skeleton skeleton--block" />
          <div className="skeleton skeleton--block" />
        </div>
      ) : loadState === 'error' || !data ? (
        <p className="hint">概要を読み込めませんでした。上部のメッセージを確認してください。</p>
      ) : (
        <SummaryBody data={data} vcenterNameOf={vcenterNameOf} summaryFailed={bannerShown} />
      )}
    </div>
  )
}

/** 概要の本体（統計・要注意イベント・アラームとタスク・種別・ホスト）。 */
function SummaryBody({ data, vcenterNameOf, summaryFailed }: {
  data: Summary
  vcenterNameOf: (vcenterId: string) => string | undefined
  /** 上の帯（本体の失敗）が出ているか。出ている間はアラームの欄の失敗を読み上げない */
  summaryFailed: boolean
}) {
  const { timeZone } = useTimeZone()
  const notableRows = asArray<EventRow>(data.top_notable_events)
  const topEventTypesRows = asArray<Summary['top_event_types_24h'][number]>(
    data.top_event_types_24h,
  )
  const highCpuRows = asArray<SummaryHostMetricRow>(data.high_cpu_hosts)
  const highMemRows = asArray<SummaryHostMetricRow>(data.high_mem_hosts)

  return (
    <>
      <div className="stats">
        <div className="stat">
          <span className="label">登録 vCenter</span>
          <span className="num">{data.vcenter_count}</span>
        </div>
        <div className="stat">
          <span className="label">24h イベント</span>
          <span className="num">{data.events_last_24h}</span>
          <span className="stat__spark" title="直近24時間の時間別件数">
            <Sparkline values={data.events_last_24h_hourly} />
          </span>
        </div>
        <div className={data.notable_events_last_24h > 0 ? 'stat stat--alert' : 'stat'}>
          <span className="label">24h 要注意（スコア≥40）</span>
          <span className="num">{data.notable_events_last_24h}</span>
          <span className="stat__spark" title="直近24時間の時間別件数">
            <Sparkline values={data.notable_events_last_24h_hourly} />
          </span>
        </div>
      </div>

      <details open className="toolbar__filters-details summary-panel__notable-details">
        <summary className="toolbar__filters-summary">
          <span className="toolbar__filters-summary__title">要注意イベント（上位）</span>
          <span className="toolbar__filters-summary__preview">
            {notableRows.length === 0 ? '該当なし' : `${notableRows.length} 件`}
          </span>
        </summary>
        {notableRows.length === 0 ? (
          <p className="table-empty">直近24時間に該当するイベントはありません</p>
        ) : (
        <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>時刻</th>
              <th>種別</th>
              <th>ガイド</th>
              <th>対象</th>
              <th>スコア</th>
              <th>メッセージ</th>
              <th>運用メモ</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {notableRows.map((e) => (
              <tr
                key={e.id}
                className={
                  shouldHighlightEventRowForAction(e.type_guide) ? 'event-row--action-required' : undefined
                }
              >
                <td>{formatIsoInTimeZone(e.occurred_at, timeZone)}</td>
                <td className="summary-notable-type-cell">{withDotBreaks(e.event_type)}</td>
                <td className="event-type-guide-cell">
                  {e.type_guide ? (
                    <div className="event-type-guide-cell__wrap">
                      <details className="event-type-guide-details">
                        <summary className="event-type-guide-summary">表示</summary>
                        <EventTypeGuideBody guide={e.type_guide} />
                      </details>
                      <div
                        className="event-type-guide-popover"
                        role="tooltip"
                        aria-hidden="true"
                      >
                        <EventTypeGuideBody guide={e.type_guide} />
                      </div>
                    </div>
                  ) : (
                    '—'
                  )}
                </td>
                <EventEntityCell event={e} vcenterName={vcenterNameOf(e.vcenter_id)} />
                <td>
                  <ScoreBadge score={e.notable_score} />
                </td>
                <td className="msg">{e.message}</td>
                <td className="event-comment-cell event-comment-cell--readonly">
                  {e.user_comment ?? '—'}
                </td>
                <td>
                  <TimelineLink
                    at={e.occurred_at}
                    vcenterId={e.vcenter_id}
                    entity={e.entity_name}
                    entityMoid={e.vcenter_id ? e.entity_moid : undefined}
                    ariaLabel={`${e.entity_name || e.event_type}（${formatIsoInTimeZone(e.occurred_at, timeZone)}）をタイムラインで見る`}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        )}
      </details>

      {/* 収集が無効なら、それぞれ 1 行の案内になる */}
      <div className="summary-panel__collections">
        {/* 上の帯（本体の失敗）が出ている間だけ、欄の失敗の読み上げを外す（AttentionSection と同じ） */}
        <AlarmSummary announceError={!summaryFailed} />
        <RunningTaskSummary announceError={!summaryFailed} />
      </div>

      <details className="toolbar__filters-details summary-panel__event-type-details">
        <summary className="toolbar__filters-summary">
          <span className="toolbar__filters-summary__title">イベント種別（直近24h 件数上位）</span>
          <span className="toolbar__filters-summary__preview">
            {topEventTypesRows.length === 0 ? '該当なし' : `${topEventTypesRows.length} 件`}
          </span>
        </summary>
        {topEventTypesRows.length === 0 ? (
          <p className="table-empty">直近24時間に該当するイベントはありません</p>
        ) : (
        <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">順位</th>
              <th scope="col">種別</th>
              <th scope="col">ガイド</th>
              <th scope="col">件数</th>
              <th scope="col">スコア</th>
            </tr>
          </thead>
          <tbody>
            {topEventTypesRows.map((row, i) => (
              <tr
                key={`${row.event_type}-${i}`}
                className={
                  shouldHighlightEventRowForAction(row.type_guide) ? 'event-row--action-required' : undefined
                }
              >
                <td>{i + 1}</td>
                <td className="msg">{row.event_type}</td>
                <td className="event-type-guide-cell">
                  {row.type_guide ? (
                    <div className="event-type-guide-cell__wrap">
                      <details className="event-type-guide-details">
                        <summary className="event-type-guide-summary">表示</summary>
                        <EventTypeGuideBody guide={row.type_guide} />
                      </details>
                      <div
                        className="event-type-guide-popover"
                        role="tooltip"
                        aria-hidden="true"
                      >
                        <EventTypeGuideBody guide={row.type_guide} />
                      </div>
                    </div>
                  ) : (
                    '—'
                  )}
                </td>
                <td>{row.event_count}</td>
                <td>
                  <ScoreBadge score={row.max_notable_score} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        )}
      </details>

      <details open className="toolbar__filters-details summary-panel__host-metric-details">
        <summary className="toolbar__filters-summary">
          <span className="toolbar__filters-summary__title">高 CPU ホスト（直近24h サンプル上位）</span>
          <span className="toolbar__filters-summary__preview">
            {highCpuRows.length === 0 ? '該当なし' : `${highCpuRows.length} 件`}
          </span>
        </summary>
        {highCpuRows.length === 0 ? (
          <p className="table-empty">直近24時間に該当するホストはありません</p>
        ) : (
        <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>vCenter</th>
              <th>ホスト</th>
              <th>CPU %</th>
              <th>時刻</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {highCpuRows.map((h, i) => (
              <tr key={`${h.vcenter_id}-${h.entity_moid}-${i}`}>
                <td>{h.vcenter_label}</td>
                <td>{h.entity_name}</td>
                <td>{h.value.toFixed(1)}</td>
                <td>{formatIsoInTimeZone(h.sampled_at, timeZone)}</td>
                <td>
                  <TimelineLink
                    at={h.sampled_at}
                    vcenterId={h.vcenter_id}
                    entity={h.entity_name}
                    entityMoid={h.vcenter_id ? h.entity_moid : undefined}
                    ariaLabel={`${h.entity_name}・CPU（${formatIsoInTimeZone(h.sampled_at, timeZone)}）をタイムラインで見る`}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        )}
      </details>

      <details open className="toolbar__filters-details summary-panel__host-metric-details">
        <summary className="toolbar__filters-summary">
          <span className="toolbar__filters-summary__title">
            高メモリ使用率ホスト（直近24h サンプル上位）
          </span>
          <span className="toolbar__filters-summary__preview">
            {highMemRows.length === 0 ? '該当なし' : `${highMemRows.length} 件`}
          </span>
        </summary>
        {highMemRows.length === 0 ? (
          <p className="table-empty">直近24時間に該当するホストはありません</p>
        ) : (
        <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>vCenter</th>
              <th>ホスト</th>
              <th>メモリ %</th>
              <th>時刻</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {highMemRows.map((h, i) => (
              <tr key={`${h.vcenter_id}-${h.entity_moid}-mem-${i}`}>
                <td>{h.vcenter_label}</td>
                <td>{h.entity_name}</td>
                <td>{h.value.toFixed(1)}</td>
                <td>{formatIsoInTimeZone(h.sampled_at, timeZone)}</td>
                <td>
                  <TimelineLink
                    at={h.sampled_at}
                    vcenterId={h.vcenter_id}
                    entity={h.entity_name}
                    entityMoid={h.vcenter_id ? h.entity_moid : undefined}
                    ariaLabel={`${h.entity_name}・メモリ（${formatIsoInTimeZone(h.sampled_at, timeZone)}）をタイムラインで見る`}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        )}
      </details>
    </>
  )
}
