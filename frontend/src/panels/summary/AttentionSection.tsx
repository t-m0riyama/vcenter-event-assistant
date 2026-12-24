import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import './AttentionSection.css'
import { beginNewAlertsView, NEW_ALERTS_KNOWN_EVENT, type NewAlertSource } from '../../alerts/newAlertCount'
import { alertConditionText } from '../../alerts/stateConditions'
import { apiGet } from '../../api'
import {
  dashboardDetectedPatternsSchema,
  dashboardFiringAlertsSchema,
  type DashboardDetectedPatterns,
  type DashboardFiringAlerts,
} from '../../api/schemas'
import { incidentListSchema } from '../../api/schemas/incidents'
import { ListState } from '../../components/ListState'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useIntervalWhenEnabled } from '../../hooks/useIntervalWhenEnabled'
import { useListLoad, type ListLoad } from '../../hooks/useListLoad'
import { useAutoRefreshPreferences } from '../../preferences/useAutoRefreshPreferences'
import { buildAppHash } from '../../routing/appHashRouting'
import { incidentHash, INCIDENTS_HASH } from '../../routing/incidentHash'
import {
  buildTimelineHash,
  DEFAULT_TIMELINE_CONDITIONS,
  TIMELINE_ENTRY_HALF_WIDTH_MS,
} from '../../routing/timelineHash'
import { parseActiveAlarms, type ActiveAlarms } from '../alarms/activeAlarms'
import { INCIDENT_STATUS_BADGES, INCIDENT_STATUS_LABELS } from '../incidents/incidentLabels'
import { LEVEL_BADGE_CLASS, LEVEL_LABELS } from '../timeline/timelineLabels'

/** 区画ごとに出す先頭の行数（API の上限と同じ）。1366×768 で 4 種類の件数が最初の画面に入る高さにする。 */
const ROWS_LIMIT = 3
const INCIDENTS_PATH = `/api/incidents?${new URLSearchParams([
  ['status', 'open'],
  ['status', 'monitoring'],
  ['limit', String(ROWS_LIMIT)],
]).toString()}`

type IncidentList = ReturnType<typeof incidentListSchema.parse>

const parseFiring = (raw: unknown): DashboardFiringAlerts => dashboardFiringAlertsSchema.parse(raw)
const parsePatterns = (raw: unknown): DashboardDetectedPatterns => dashboardDetectedPatternsSchema.parse(raw)
const parseIncidents = (raw: unknown): IncidentList => incidentListSchema.parse(raw)

/** 1 つの区画の取得。区画ごとに読み込み中・失敗・再試行を持ち、ほかの区画の失敗に巻き込まれない。 */
function useAttentionLoad<T>(
  path: string,
  parse: (raw: unknown) => T,
  /**
   * 読み終えたら、新しいアラートの件数（Issue #556）のこの種類を見たことにする（表示中で、``when`` が真のときだけ）。
   * ``when`` は、区画が新しいものをすべて出せたかを応答から判断する（一部の取得が失敗していれば見たことにしない）。
   */
  seen?: { source: NewAlertSource; shown: RefObject<boolean>; when?: (value: T) => boolean },
) {
  const [data, setData] = useState<T | null>(null)
  const source = seen?.source
  const shown = seen?.shown
  const when = seen?.when
  const query = useMemo(
    () => ({
      key: path,
      fetch: async (signal: AbortSignal) => {
        // 読み始めた時点で分かっていた新しいアラートまでを、読み終えたときに見たことにする
        const markSeen = source ? beginNewAlertsView(source) : null
        return { value: parse(await apiGet<unknown>(path, signal)), markSeen }
      },
    }),
    [path, parse, source],
  )
  const list = useListLoad(query, {
    onData: ({ value, markSeen }) => {
      setData(value)
      markSeen?.(shown?.current === true && (when === undefined || when(value)))
    },
    onClear: () => setData(null),
  })
  return { data, list }
}

/** 重大アラームの件数と行。タイムラインの「現在のアラーム」と同じく、正常に取得できた vCenter の重大だけを数える。 */
type AlarmView = {
  state: 'no-vcenters' | 'disabled' | 'unavailable' | 'checked'
  count: number
  rows: ActiveAlarms['items']
  readyCount: number
  enabledCount: number
}

/** 有効な vCenter のアラームをすべて取得できたか。一部でも欠けていれば、重大アラームを見たことにしない */
function allAlarmsChecked(data: ActiveAlarms): boolean {
  const view = summarizeAlarms(data)
  return view.state === 'checked' && view.readyCount === view.enabledCount
}

function summarizeAlarms(data: ActiveAlarms): AlarmView {
  const sources = data.vcenters
  const enabled = sources.filter((s) => s.status !== 'disabled')
  const ready = sources.filter((s) => s.status === 'ready')
  const readyIds = new Set(ready.map((s) => s.vcenter_id))
  const state = sources.length === 0 ? 'no-vcenters' : enabled.length === 0 ? 'disabled' : ready.length === 0 ? 'unavailable' : 'checked'
  return {
    state,
    count: ready.reduce((sum, s) => sum + (s.red_count ?? 0), 0),
    // API は重大を先に、新しい順に返す。古い情報・取得失敗の前回値は件数と同じく含めない
    rows: data.items.filter((item) => item.severity === 'red' && readyIds.has(item.vcenter_id)),
    readyCount: ready.length,
    enabledCount: enabled.length,
  }
}

const ALARM_UNCHECKED: Record<Exclude<AlarmView['state'], 'checked'>, string> = {
  'no-vcenters': 'vCenter が登録されていないため、確かめていません',
  disabled: 'アラームの収集が無効のため、確かめていません',
  unavailable: 'アラームを取得できていないため、確かめていません',
}

function countLabel(count: number | null): string {
  return count === null ? '—' : `${count} 件`
}

function AttentionCard({ id, title, noun, count, list, hasData, announceError, children }: {
  id: string
  title: string
  /** 失敗の文の主語 */
  noun: string
  /** 件数。取得できていない・確かめていないときは null（「—」。0 件と区別する） */
  count: number | null
  list: ListLoad
  hasData: boolean
  announceError: boolean
  children: ReactNode
}) {
  const { timeZone } = useTimeZone()
  const titleId = `summary-attention-${id}`
  return (
    <section
      className={count !== null && count > 0 ? 'summary-attention__card summary-attention__card--has-items' : 'summary-attention__card'}
      aria-labelledby={titleId}
    >
      <div className="summary-attention__card-head">
        <h3 id={titleId} className="summary-attention__card-title">{title}</h3>
        <span className="summary-attention__count" data-testid="attention-count">{countLabel(count)}</span>
      </div>
      <ListState
        list={list}
        noun={noun}
        hasRows={hasData}
        timeZone={timeZone}
        empty=""
        className="summary-attention__body"
        announceError={announceError}
        // 本体の失敗の間は再試行が 4 つ並ぶので、どの区画のものか名前で分かるようにする
        retryLabel={`${title}を再試行`}
      >
        {children}
      </ListState>
    </section>
  )
}

/** 1 行。名前（対象を添える）は 1 行に収めて省略し、全体は title で見せる。下の段に時刻などを添える。 */
function Row({ badge, badgeClass, link, meta }: { badge: string; badgeClass: string; link: ReactNode; meta: string }) {
  return (
    <li className="summary-attention__row">
      <span className={badgeClass}>{badge}</span>
      <span className="summary-attention__link">{link}</span>
      <span className="summary-attention__meta" title={meta}>{meta}</span>
    </li>
  )
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="summary-attention__empty">{children}</p>
}

function Note({ children }: { children: ReactNode }) {
  return <p className="summary-attention__note">{children}</p>
}

function More({ hidden, href, label }: { hidden: number; href: string; label: string }) {
  if (hidden <= 0) return null
  return (
    <a className="summary-attention__more" href={href}>
      {label}
    </a>
  )
}

/** リンクの文字。同じ名前のパターンやルールが並んでも見分けられるよう、対象名を添える */
function withTarget(name: string, target: string | null | undefined) {
  return target ? `${name}・${target}` : name
}

type PatternRow = DashboardDetectedPatterns['items'][number]

/**
 * 障害パターンの 1 行の中身。まとまり（Issue #573）は共通の対象と台数を出し、vCenter と期間だけでタイムラインを開く
 * （クラスタの moid で絞ると、ホストのパターンは出ないため）。単独の検知は対象で絞ったタイムラインを開く。
 */
function patternRowView(p: PatternRow) {
  const group = p.group
  if (!group) {
    return {
      target: p.entity_name ?? p.entity_moid, first: p.first_utc, last: p.last_utc, eventCount: p.event_count,
      entity: p.entity_name, entityMoid: p.entity_moid as string | null,
    }
  }
  const scope = group.scope_kind === 'device'
    ? `デバイス ${group.device_id ?? '不明'}`
    : `クラスタ ${group.scope_name || group.scope_moid || '不明'}`
  return {
    target: `${scope} のホスト ${group.host_count} 台`, first: group.first_utc, last: group.last_utc,
    eventCount: group.event_count, entity: null, entityMoid: null,
  }
}

/** 下の段の文（時刻、vCenter が 2 台以上なら vCenter 名、ほか） */
function metaText(...parts: (string | null | undefined)[]) {
  return parts.filter(Boolean).join('・')
}

const noVcenterName = () => undefined

/**
 * 概要の先頭の「対処が必要なもの」（Issue #542）。発火中のアラート・重大アラーム・直近 24 時間の障害パターン・
 * 未解決のインシデントの件数と先頭の行を出し、各行から起点付きのタイムラインかインシデントの詳細を開く。
 */
export function AttentionSection({ active = true, summaryFailed = false, vcenterNameOf = noVcenterName, headAction }: {
  active?: boolean
  /** 見出しの行の右に置く操作（症状から調査を始める入口、Issue #554）。行を増やさないよう見出しと並べる。 */
  headAction?: ReactNode
  /**
   * 概要の本体の取得が失敗し、上の帯が既に失敗を知らせているか。そのときは区画の失敗を alert として重ねず、
   * 区画の中に理由と「再試行」だけを出す。区画だけが失敗したときは、区画の中の alert で知らせる。
   */
  summaryFailed?: boolean
  /** 行に添える vCenter 名。1 台だけなら undefined を返す（Issue #543 と同じ規則） */
  vcenterNameOf?: (vcenterId: string) => string | undefined
}) {
  const { timeZone } = useTimeZone()
  const { autoRefreshEnabled, autoRefreshIntervalMinutes } = useAutoRefreshPreferences()
  const activeRef = useRef(active)
  useLayoutEffect(() => {
    activeRef.current = active
  })
  const alerts = useAttentionLoad('/api/dashboard/firing-alerts', parseFiring, { source: 'fired', shown: activeRef })
  const alarms = useAttentionLoad('/api/alarms/active', parseActiveAlarms, {
    source: 'alarms',
    shown: activeRef,
    when: allAlarmsChecked,
  })
  const patterns = useAttentionLoad('/api/dashboard/detected-patterns', parsePatterns)
  const incidents = useAttentionLoad(INCIDENTS_PATH, parseIncidents)

  const loadsRef = useRef<ListLoad[]>([])
  useLayoutEffect(() => {
    loadsRef.current = [alerts.list, alarms.list, patterns.list, incidents.list]
  })

  // 自動更新は表示を残したまま取り直し、同じ区画の進行中の取得があればそれに合流する
  const autoRefresh = useCallback(() => {
    for (const list of loadsRef.current) void list.load({ background: true })
  }, [])
  useIntervalWhenEnabled(autoRefreshEnabled && active, autoRefreshIntervalMinutes * 60_000, autoRefresh)

  // パネルは隠れてもマウントされたまま。ほかのタブから戻ったら、表示を残したまま新しく取り直す
  // （隠れる前に始まった取得の応答は捨てる。対処が必要なものは古いまま見せない）
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) {
      for (const list of loadsRef.current) void list.load({ background: true, force: true })
    }
    wasActiveRef.current = active
  }, [active])

  // 開いたまま読み込み直したタブでは、件数の基準が分かる前に区画を読み終えて見たことにできない。
  // 最初の応答で基準が分かったら、表示中なら発火と重大アラームの区画を表示を残したまま読み直す
  useEffect(() => {
    const onKnown = () => {
      if (!activeRef.current) return
      for (const list of loadsRef.current.slice(0, 2)) void list.load({ background: true, force: true })
    }
    window.addEventListener(NEW_ALERTS_KNOWN_EVENT, onKnown)
    return () => window.removeEventListener(NEW_ALERTS_KNOWN_EVENT, onKnown)
  }, [])

  const time = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  const vcenterOf = (id: string | null | undefined) => (id ? vcenterNameOf(id) : undefined)
  const alarmView = alarms.data ? summarizeAlarms(alarms.data) : null
  const alarmPartial = alarmView !== null && alarmView.state === 'checked' && alarmView.readyCount < alarmView.enabledCount
  const alarmRows = alarmView ? alarmView.rows.slice(0, ROWS_LIMIT) : []
  // 有効なルールが無ければ確かめていないので、件数は「0 件」ではなく「—」にする
  const alertsChecked = alerts.data !== null && alerts.data.enabled_rule_count > 0
  const omittedPatterns = patterns.data?.omitted_patterns.length ?? 0
  // まとまりを 1 件と数える（古い API には rows_total が無い）。
  const patternCount = patterns.data ? patterns.data.rows_total ?? patterns.data.total : null

  const allReady = [alerts.list, alarms.list, patterns.list, incidents.list].every((l) => l.status === 'ready')
  let overall: string | null = null
  if (allReady && alerts.data && alarmView && patterns.data && incidents.data) {
    const total = alerts.data.total + (alarmView.state === 'checked' ? alarmView.count : 0) + (patternCount ?? 0) + incidents.data.total
    if (total === 0) {
      // 確かめていない・一部しか確かめていないものを括弧に書き、「ありません」と言い切らない
      const unchecked = [
        alarmView.state !== 'checked' ? 'アラーム' : alarmPartial ? '一部の vCenter のアラーム' : null,
        alertsChecked ? null : 'アラート',
        omittedPatterns > 0 ? '障害パターンの一部' : null,
      ].filter(Boolean)
      overall = unchecked.length === 0
        ? '確かめた範囲で、対処が必要なものはありません。'
        : `確かめた範囲で、対処が必要なものはありません（${unchecked.join('・')}は確かめていません）。`
    }
  }

  return (
    <section className="summary-attention" aria-labelledby="summary-attention-title">
      <div className="summary-attention__head">
        <h2 id="summary-attention-title" className="summary-attention__title">対処が必要なもの</h2>
        {overall && <p className="summary-attention__overall">{overall}</p>}
        {headAction && <div className="summary-attention__head-action">{headAction}</div>}
      </div>
      <div className="summary-attention__grid">
        <AttentionCard
          id="alerts"
          title="発火中のアラート"
          noun="発火中のアラート"
          count={alertsChecked ? alerts.data!.total : null}
          list={alerts.list}
          announceError={!summaryFailed}
          hasData={alerts.data !== null}
        >
          {alerts.data && (alerts.data.items.length === 0 ? (
            <Empty>
              {alerts.data.enabled_rule_count === 0
                ? '有効なアラートルールが無いため、確かめていません'
                : `有効なルール ${alerts.data.enabled_rule_count} 件で、発火中のアラートはありません`}
            </Empty>
          ) : (
            <>
              <ul className="summary-attention__rows">
                {alerts.data.items.map((a) => {
                  // 共通の対象の鍵（Issue #573）は表示名だけを出し、リンクは vCenter と時刻だけにする（entity_moid が null）
                  const target = a.scope_name ?? a.entity_name ?? a.target_label ?? a.entity_moid
                  const text = withTarget(a.rule_name, target)
                  return (
                    <Row
                      key={`${a.rule_id}:${a.context_key}`}
                      badge={LEVEL_LABELS[a.alert_level]}
                      badgeClass={LEVEL_BADGE_CLASS[a.alert_level]}
                      link={(
                        <TimelineLink
                          at={a.fired_at}
                          vcenterId={a.vcenter_id}
                          entity={a.entity_name}
                          entityMoid={a.vcenter_id ? a.entity_moid : undefined}
                          ariaLabel={`${a.rule_name}（${target ? `${target}・` : ''}${time(a.fired_at)}）をタイムラインで開く`}
                          title={text}
                        >
                          {text}
                        </TimelineLink>
                      )}
                      meta={metaText(time(a.fired_at), vcenterOf(a.vcenter_id), alertConditionText(a))}
                    />
                  )
                })}
              </ul>
              {/* 通知履歴は発火中で絞れないので、残りの件数だけ示して通知履歴を開く */}
              {alerts.data.total > alerts.data.items.length && (
                <p className="summary-attention__more">
                  {`ほか ${alerts.data.total - alerts.data.items.length} 件・`}
                  <a href={buildAppHash('alerts')}>通知履歴を開く</a>
                </p>
              )}
            </>
          ))}
        </AttentionCard>

        <AttentionCard
          id="alarms"
          title="重大アラーム"
          noun="アラーム"
          count={alarmView && alarmView.state === 'checked' ? alarmView.count : null}
          list={alarms.list}
          announceError={!summaryFailed}
          hasData={alarmView !== null}
        >
          {alarmView && (
            <>
              {alarmView.state !== 'checked' ? (
                <Empty>{ALARM_UNCHECKED[alarmView.state]}</Empty>
              ) : alarmView.count === 0 ? (
                <Empty>{`${alarmView.readyCount} 台の vCenter で、重大アラームはありません`}</Empty>
              ) : alarmRows.length === 0 ? (
                // 件数はあるが、先頭のページに行が入っていない（一覧は 1 ページ 50 件）
                <Empty>重大アラームの行はタイムラインで確かめてください</Empty>
              ) : (
                <ul className="summary-attention__rows">
                  {alarmRows.map((item) => {
                    const name = item.alarm_name ?? item.alarm_moid
                    const target = item.entity_name ?? item.entity_moid
                    const text = withTarget(name, target)
                    return (
                      <Row
                        key={`${item.vcenter_id}:${item.alarm_key}:${item.entity_moid}`}
                        badge="重大"
                        badgeClass="badge badge--critical"
                        link={(
                          <TimelineLink
                            at={item.triggered_at}
                            vcenterId={item.vcenter_id}
                            entity={item.entity_name}
                            entityMoid={item.entity_moid}
                            ariaLabel={`${name}（${target}・${time(item.triggered_at)}）をタイムラインで開く`}
                            title={text}
                          >
                            {text}
                          </TimelineLink>
                        )}
                        meta={metaText(time(item.triggered_at), vcenterOf(item.vcenter_id))}
                      />
                    )
                  })}
                </ul>
              )}
              {alarmPartial && (
                <Note>{`${alarmView.readyCount}/${alarmView.enabledCount} 台の vCenter だけを確かめました`}</Note>
              )}
              {alarmView.state === 'checked' && (
                <More
                  hidden={alarmView.count - alarmRows.length}
                  href={buildTimelineHash(DEFAULT_TIMELINE_CONDITIONS)}
                  label={`ほか ${alarmView.count - alarmRows.length} 件の重大アラームをタイムラインで見る`}
                />
              )}
            </>
          )}
        </AttentionCard>

        <AttentionCard
          id="patterns"
          title="障害パターン（直近 24 時間）"
          noun="障害パターン"
          count={patternCount}
          list={patterns.list}
          announceError={!summaryFailed}
          hasData={patterns.data !== null}
        >
          {patterns.data && (
            <>
              {patterns.data.items.length === 0 ? (
                <Empty>
                  {omittedPatterns > 0
                    ? `${patterns.data.pattern_count} パターンのうち ${patterns.data.pattern_count - omittedPatterns} パターンで、検知はありません`
                    : `組み込みの ${patterns.data.pattern_count} パターンで、検知はありません`}
                </Empty>
              ) : (
                <ul className="summary-attention__rows">
                  {patterns.data.items.map((p) => {
                    const { target, first, last, eventCount, entity, entityMoid } = patternRowView(p)
                    const text = withTarget(p.title, target)
                    // 起点は最後の時刻。最初の時刻まで入るよう、期間を検知（まとまり）の区間より広げる
                    const span = parseApiUtcInstantMs(last) - parseApiUtcInstantMs(first)
                    const halfWidthMs = Math.max(TIMELINE_ENTRY_HALF_WIDTH_MS, Number.isFinite(span) ? span + 5 * 60_000 : 0)
                    return (
                      <Row
                        key={`${p.group ? `group:${p.group.scope_kind}:${p.group.scope_moid ?? p.group.device_id ?? ''}` : 'detection'}:${p.pattern_id}:${p.vcenter_id}:${p.entity_moid}:${p.device_id ?? ''}:${p.first_utc}`}
                        badge={LEVEL_LABELS[p.level]}
                        badgeClass={LEVEL_BADGE_CLASS[p.level]}
                        link={(
                          <TimelineLink
                            at={last}
                            vcenterId={p.vcenter_id}
                            entity={entity}
                            entityMoid={entityMoid}
                            halfWidthMs={halfWidthMs}
                            ariaLabel={`${p.title}（${target}・${time(last)}）をタイムラインで開く`}
                            title={text}
                          >
                            {text}
                          </TimelineLink>
                        )}
                        meta={metaText(time(last), vcenterOf(p.vcenter_id), `${eventCount} 件`)}
                      />
                    )
                  })}
                </ul>
              )}
              {omittedPatterns > 0 && (
                <Note>{`件数が多いため、${omittedPatterns} パターンの判定を省きました`}</Note>
              )}
              <More
                hidden={(patternCount ?? 0) - patterns.data.items.length}
                href={buildTimelineHash({ ...DEFAULT_TIMELINE_CONDITIONS, range: { mode: 'rolling', durationMs: 24 * 3_600_000 } })}
                label={`ほか ${(patternCount ?? 0) - patterns.data.items.length} 件の障害パターンをタイムラインで見る`}
              />
            </>
          )}
        </AttentionCard>

        <AttentionCard
          id="incidents"
          title="未解決のインシデント"
          noun="インシデント"
          count={incidents.data?.total ?? null}
          list={incidents.list}
          announceError={!summaryFailed}
          hasData={incidents.data !== null}
        >
          {incidents.data && (incidents.data.items.length === 0 ? (
            <Empty>対応中・様子見のインシデントはありません</Empty>
          ) : (
            <>
              <ul className="summary-attention__rows">
                {incidents.data.items.map((incident) => (
                  <Row
                    key={incident.id}
                    badge={INCIDENT_STATUS_LABELS[incident.status]}
                    badgeClass={INCIDENT_STATUS_BADGES[incident.status]}
                    link={<a href={incidentHash(incident.id)} title={incident.title}>{incident.title}</a>}
                    meta={metaText(
                      incident.level ? LEVEL_LABELS[incident.level] : null,
                      `更新 ${time(incident.updated_at)}`,
                    )}
                  />
                ))}
              </ul>
              <More
                hidden={incidents.data.total - incidents.data.items.length}
                href={INCIDENTS_HASH}
                label={`ほか ${incidents.data.total - incidents.data.items.length} 件のインシデントを一覧で見る`}
              />
            </>
          ))}
        </AttentionCard>
      </div>
    </section>
  )
}
