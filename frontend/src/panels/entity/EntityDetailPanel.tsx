import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { getEntitySummary } from '../../api/entities'
import type { EntitySummaryResponse } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { parseAppHash } from '../../routing/appHashRouting'
import {
  entityDetailHash,
  entityFromHash,
  entityKindOf,
  type EntityRangeKey,
  type ParsedEntityHash,
} from '../../routing/entityHash'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS, TIMELINE_ROLLING_PRESETS } from '../../routing/timelineHash'
import { formatTimelineEndpoints } from '../timeline/formatTimelineRangeLabel'
import { ENTITY_TYPE_LABELS } from '../timeline/timelineLabels'
import { ENTITY_SECTIONS, type EntityCountKey, type EntitySection } from './entitySections'
import { EntitySectionList } from './EntitySectionList'
import { useEntityPeriod } from './useEntityPeriod'
import { useEntitySectionLoad } from './useEntitySectionLoad'
import './EntityDetailPanel.css'

type SummaryResult = { kind: 'ok'; data: EntitySummaryResponse } | { kind: 'not_found' }

const STATUS_LABELS: Record<EntitySummaryResponse['status'], string> = {
  ok: '記録あり',
  stale: '記録が古い',
  absent_at_time: '現在の一覧にない',
  unknown_target: '構成の記録に無い',
  unsupported_type: '範囲外の種類',
  not_recorded: '未収集',
}

/** 構成の記録にある対象の状態。ほかの状態（not_recorded・unknown_target）では、構成の記録で決まる区画を出さない。 */
const IN_INVENTORY_STATUSES: ReadonlySet<EntitySummaryResponse['status']> = new Set(['ok', 'stale', 'absent_at_time'])

/** 登録されていない vCenter の 404（`api/routes/entities.py`）。経路が無い古いサーバーの 404 と見分ける。 */
function isUnknownVCenter(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404 && error.detail === 'vCenter not found'
}

const NO_METRICS_NOTE = 'クラスタとネットワークには、メトリクスと現在の状態の記録がありません（収集していない種類のため）。'

function readHash(): ParsedEntityHash {
  return entityFromHash(window.location.hash) ?? { ok: false, reason: '対象の詳細の URL ではありません。' }
}

function typeLabel(entityType: string | null): string {
  if (entityType === null) return '種類不明'
  return ENTITY_TYPE_LABELS[entityType] ?? entityType
}

function timelineHref(vcenterId: string, moid: string, range: EntityRangeKey): string {
  const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.key === range) ?? TIMELINE_ROLLING_PRESETS[2]
  return buildTimelineHash({
    ...DEFAULT_TIMELINE_CONDITIONS,
    range: { mode: 'rolling', durationMs: preset.durationMs },
    vcenterId,
    entityMoid: moid,
  })
}

function StatusMessage({ data, timeZone }: { data: EntitySummaryResponse; timeZone: string }) {
  const format = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  switch (data.status) {
    case 'ok':
      return null
    case 'stale':
      return (
        <p className="entity-detail__status">
          {`構成の記録が古くなっています（最後の同期: ${data.last_success_at ? format(data.last_success_at) : '—'}）。`}
        </p>
      )
    case 'absent_at_time':
      return (
        <p className="entity-detail__status">
          {data.target.removed_at
            ? `現在の一覧にありません（${format(data.target.removed_at)} に見えなくなりました）。`
            : '現在の一覧にありません。'}
        </p>
      )
    case 'unknown_target':
      return (
        <>
          <p className="entity-detail__status">この対象は、構成の記録に見つかりません。</p>
          {data.last_seen_name !== null && <p className="hint">名前は、最新のイベントでの名前です。</p>}
        </>
      )
    case 'unsupported_type':
      return (
        <p className="entity-detail__status">
          {`この種類の対象（${data.target.entity_type ?? '不明'}）の詳細は出せません。`}
        </p>
      )
    case 'not_recorded':
      return (
        <>
          <p className="entity-detail__status">まだ構成を収集していません。</p>
          <p className="hint"><a href="#/settings/vcenters">設定の vCenter 一覧</a>で収集状態を確認できます。</p>
        </>
      )
  }
}

/**
 * 対象（VM・ホスト・データストア・クラスタ・ネットワーク）の詳細画面（Issue #553）。
 *
 * 開いている対象と期間は URL（`#/entity/<vCenter>/<moid>?range=`）だけで決める。表示中の URL の変更だけを読み、
 * 期間の変更は表示中だけ URL に書く（ほかのタブのパネルと同じ守り）。隠れている間は読み込まない。
 */
export function EntityDetailPanel({
  active, onBack, sections = ENTITY_SECTIONS, perfSampleIntervalSeconds = null, eventRetentionDays = null,
}: {
  active: boolean
  /** 「戻る」。入る直前の画面（無ければ概要）へ移すのは App が持つ。 */
  onBack: () => void
  /** 区画の一覧（テストで差し替える）。 */
  sections?: readonly EntitySection[]
  /** 性能の収集の間隔（秒）。App が設定（`/api/config`）から渡す。読む前は null。 */
  perfSampleIntervalSeconds?: number | null
  /** イベントの保持期間（日）。過去の検知の区画の説明に使う。読む前は null。 */
  eventRetentionDays?: number | null
}) {
  const { timeZone } = useTimeZone()
  const [parsed, setParsed] = useState<ParsedEntityHash>(readHash)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const rangeId = useId()

  useEffect(() => {
    const onHashChange = () => {
      // ほかのタブの URL は読まない（隠れている間に対象を取り違えない）。詳細画面に入るときは必ず URL が変わるので、
      // 表示に戻ったときの読み直しはこれで足りる
      if (parseAppHash(window.location.hash).tab === 'entity') setParsed(readHash())
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  const target = parsed.ok ? { vcenterId: parsed.vcenterId, moid: parsed.moid } : null
  const targetKey = target ? JSON.stringify([target.vcenterId, target.moid]) : null

  useEffect(() => {
    // 入ったとき（表示に戻ったとき・対象を変えたとき）は見出しへ。期間だけの変更では移さない
    if (active) headingRef.current?.focus()
  }, [active, targetKey])

  // 区画が読む期間はパネルで 1 回だけ決め、全区画に渡す（4.1）。対象か期間の種類が変わったとき、表示に戻ったとき、
  // 自動更新の間隔ごとに決め直す
  const scopeKey = parsed.ok ? JSON.stringify([parsed.vcenterId, parsed.moid, parsed.range]) : null
  const period = useEntityPeriod({ scopeKey, range: parsed.ok ? parsed.range : '24h', active })
  const headerRevision = useSameScopeRevision(period.revision, scopeKey)

  const [summary, setSummary] = useState<{ key: string; result: SummaryResult } | null>(null)
  // 見出し（消えた時刻を含む）も、パネルが期間を進めたら表示を残したまま読み直す。消えた・一覧に戻ったを関係の区画へ
  // 渡すため。期間の種類だけを変えたときは対象が同じなので読み直さない（``headerRevision`` が進まない）
  const load = useEntitySectionLoad<SummaryResult>(
    active && target && targetKey
      ? {
        key: targetKey,
        fetch: async (signal) => {
          try {
            return { kind: 'ok', data: await getEntitySummary({ vcenter_id: target.vcenterId, entity_moid: target.moid }, signal) }
          } catch (e) {
            if (isUnknownVCenter(e)) return { kind: 'not_found' }
            throw e
          }
        },
      }
      : null,
    {
      onData: (result) => {
        if (targetKey) setSummary({ key: targetKey, result })
      },
      onClear: () => setSummary(null),
    },
    { refreshRevision: headerRevision },
  )
  // 別の対象の応答は表示しない（取り直しの間は、同じ対象の前の表示を残す）
  const result = summary !== null && summary.key === targetKey ? summary.result : null

  // 見出しの件数（計画書 4.1）。区画の応答から作り、別の対象の件数は出さない。取り直しに失敗した区画の件数は前回の値と書く
  type Count = { count: number | null; stale: boolean }
  const [counts, setCounts] = useState<{ key: string | null; values: Partial<Record<EntityCountKey, Count>> }>({ key: null, values: {} })
  const reportCount = useCallback((countKey: EntityCountKey, count: number | null, stale = false) => {
    setCounts((old) => {
      const values = old.key === targetKey ? old.values : {}
      const before = values[countKey]
      if (old.key === targetKey && before?.count === count && before.stale === stale) return old
      return { key: targetKey, values: { ...values, [countKey]: { count, stale } } }
    })
  }, [targetKey])
  const shownCounts = counts.key === targetKey ? counts.values : {}
  const data = result?.kind === 'ok' ? result.data : null

  const changeRange = (range: EntityRangeKey) => {
    if (!parsed.ok) return
    // パターンの絞り（過去の検知の区画）は期間と関係ないので残す
    const next = entityDetailHash({ vcenterId: parsed.vcenterId, moid: parsed.moid, range, pattern: parsed.pattern })
    if (active && window.location.hash !== next) {
      const { pathname, search } = window.location
      window.history.replaceState(null, '', `${pathname}${search}${next}`)
    }
    setParsed({ ...parsed, range, rangeIssue: null })
  }

  const countLabel = (value: Count | undefined) => (value === undefined || value.count === null ? '—'
    : `${value.count} 件${value.stale ? '（更新失敗・前回値）' : ''}`)
  const sectionPeriod = useMemo(() => ({ from: period.from, to: period.to }), [period.from, period.to])
  const name = data ? data.last_seen_name ?? data.target.name : null
  const title = data && name !== null ? `対象の詳細: ${name}（${typeLabel(data.target.entity_type)}）` : '対象の詳細'
  const kind = data ? entityKindOf(data.target.entity_type) : null
  const showSections = parsed.ok && data !== null && data.status !== 'unsupported_type'
  // フォーカスは読み込みの前に見出しへ移るので、名前が届いたことを控えめに知らせる
  const announcement = data && name !== null ? `${title}を開きました。` : ''

  return (
    <section className="panel entity-detail">
      <div className="entity-detail__header">
        <h2 ref={headingRef} tabIndex={-1} className="entity-detail__title">{title}</h2>
        <p className="visually-hidden" aria-live="polite">{announcement}</p>
        <div className="entity-detail__actions">
          <button type="button" className="btn btn--gray" onClick={onBack}>戻る</button>
          {parsed.ok && data && (
            <a className="entity-detail__link" href={timelineHref(parsed.vcenterId, parsed.moid, parsed.range)}>
              タイムラインで見る
            </a>
          )}
          {parsed.ok && (
            <label className="entity-detail__range" htmlFor={rangeId}>
              期間
              <select
                id={rangeId}
                value={parsed.range}
                onChange={(event) => changeRange(event.target.value as EntityRangeKey)}
              >
                {TIMELINE_ROLLING_PRESETS.map((preset) => (
                  <option key={preset.key} value={preset.key}>{preset.label}</option>
                ))}
              </select>
            </label>
          )}
        </div>

        {!parsed.ok && (
          <p className="entity-detail__status" role="alert">{`この URL では対象を開けません。${parsed.reason}`}</p>
        )}
        {parsed.ok && parsed.rangeIssue && <p className="hint">{parsed.rangeIssue}</p>}
        {parsed.ok && (
          <p className="hint entity-detail__period">{`対象の期間: ${formatTimelineEndpoints(period, timeZone, Date.parse(period.to))}`}</p>
        )}

        {parsed.ok && result === null && load.status === 'loading' && (
          <p className="hint" role="status">見出しを読み込み中…</p>
        )}
        {parsed.ok && load.status === 'error' && (
          <div className="entity-detail__error" role="alert">
            <p>{`見出しを読み込めませんでした: ${load.listError ?? ''}`}</p>
            <button type="button" className="btn btn--gray" onClick={() => void load.retry()} disabled={load.retrying}>
              {load.retrying ? '再試行中…' : '見出しを再試行'}
            </button>
          </div>
        )}
        {result?.kind === 'not_found' && (
          <p className="entity-detail__status">この vCenter は登録されていません。</p>
        )}

        {data && (
          <>
            <dl className="entity-detail__facts" role="group" aria-label="対象の情報">
              <div><dt>種類</dt><dd>{typeLabel(data.target.entity_type)}</dd></div>
              <div><dt>vCenter</dt><dd>{data.vcenter.name}</dd></div>
              <div><dt>moid</dt><dd className="entity-detail__mono">{data.target.moid}</dd></div>
              <div><dt>記録の状態</dt><dd>{STATUS_LABELS[data.status]}</dd></div>
              <div>
                <dt>最後の同期</dt>
                <dd>{data.last_success_at ? formatIsoInTimeZone(data.last_success_at, timeZone) : '—'}</dd>
              </div>
              {data.target.removed_at && (
                <div><dt>消えた時刻</dt><dd>{formatIsoInTimeZone(data.target.removed_at, timeZone)}</dd></div>
              )}
              {showSections && (
                <>
                  <div><dt>現在の重大アラーム</dt><dd>{countLabel(shownCounts.alarms)}</dd></div>
                  <div><dt>発火中のアラート</dt><dd>{countLabel(shownCounts.alerts)}</dd></div>
                  <div><dt>紐付くインシデント</dt><dd>{countLabel(shownCounts.incidents)}</dd></div>
                </>
              )}
            </dl>
            <StatusMessage data={data} timeZone={timeZone} />
            {(kind === 'cluster' || kind === 'network') && <p className="hint">{NO_METRICS_NOTE}</p>}
          </>
        )}
      </div>

      {showSections && parsed.ok && (
        <EntitySectionList
          // 対象か期間の種類が変わったら区画を作り直す（前の対象の表示を残さない）。期間が進むだけなら作り直さない
          key={JSON.stringify([parsed.vcenterId, parsed.moid, parsed.range])}
          sections={sections}
          reportCount={reportCount}
          vcenterId={parsed.vcenterId}
          moid={parsed.moid}
          kind={kind}
          entityType={data.target.entity_type}
          inInventory={IN_INVENTORY_STATUSES.has(data.status)}
          range={parsed.range}
          period={sectionPeriod}
          refreshRevision={period.revision}
          active={active}
          perfSampleIntervalSeconds={perfSampleIntervalSeconds}
          eventRetentionDays={eventRetentionDays}
          pattern={parsed.pattern ?? null}
          removedAt={data.target.removed_at}
        />
      )}
    </section>
  )
}

/**
 * ``revision`` のうち、``scopeKey`` が変わらずに進んだ回数（自動更新・表示に戻ったとき）。対象か期間の種類が変わって
 * 決め直したときは進めない（見出しは対象だけで決まるので、期間の種類の変更で読み直さない）。
 */
function useSameScopeRevision(revision: number, scopeKey: string | null): number {
  const [state, setState] = useState({ revision, scopeKey, count: 0 })
  if (state.revision === revision && state.scopeKey === scopeKey) return state.count
  const next = { revision, scopeKey, count: state.scopeKey === scopeKey ? state.count + 1 : state.count }
  setState(next)
  return next.count
}
