import { useId, useState, type Ref } from 'react'

import { ZonedRangeDetails } from '../../datetime/ZonedRangeDetails'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { isValidMetricThresholdPercent } from '../../hooks/periodMetricThresholdDefaults'
import type { useTimelineViewController } from '../../hooks/useTimelineViewController'
import {
  TIMELINE_ROLLING_PRESETS,
  TIMELINE_SOURCE_KINDS,
} from '../../routing/timelineHash'
import { describeConditionChanges } from './describeConditionChanges'
import { formatTimelineRangeLabel } from './formatTimelineRangeLabel'
import { ENTITY_TYPE_LABELS, formatPct, KIND_LABELS } from './timelineLabels'
import type { EntityCandidate } from './timelineModel'

type Controller = ReturnType<typeof useTimelineViewController>

export function TimelineConditionSummary({ c, compact = false }: { c: Controller; compact?: boolean }) {
  const { timeZone } = c
  const conditions = compact ? c.draftConditions : c.conditions
  const loadedRequest = compact ? null : c.loadedRequest
  const { selection, endpoints, resolvedAtMs } = compact ? c.draftPeriod : c.loadedPeriod ?? c.resolvedPeriod
  const rangeLabel = formatTimelineRangeLabel(selection, endpoints, timeZone, resolvedAtMs)
  const anchor = loadedRequest ? loadedRequest.anchor : conditions.anchor
  const vcenterId = loadedRequest ? loadedRequest.vcenter_id : conditions.vcenterId
  const entity = loadedRequest ? loadedRequest.entity || loadedRequest.entity_moid : conditions.entity || conditions.entityMoid
  const sources = loadedRequest ? loadedRequest.sources ?? TIMELINE_SOURCE_KINDS : conditions.sources
  const vcenterName = vcenterId
    ? c.vcenters.find(({ id }) => id === vcenterId)?.name ?? `${vcenterId.slice(0, 8)}…`
    : 'すべて'
  const scopeLabel = [vcenterId && vcenterName, entity].filter(Boolean).join('・')
  const sourceLabel = sources.length < TIMELINE_SOURCE_KINDS.length
    ? sources.map((kind) => KIND_LABELS[kind]).join('・')
    : 'すべて'

  return (
    <div className={compact ? 'timeline-condition-summary timeline-condition-summary--compact' : 'timeline-condition-summary'}
      role={compact ? undefined : 'group'} aria-label={compact ? undefined : '調査条件の要約'}
    >
      <strong title={rangeLabel}>{rangeLabel}</strong>
      {anchor && <span>起点 {formatIsoInTimeZone(anchor, timeZone)}</span>}
      {scopeLabel && <span className="timeline-condition-summary__scope">対象 {scopeLabel}</span>}
      {!compact && <>
        <span className="timeline-condition-summary__wide">vCenter {vcenterName}</span>
        <span className="timeline-condition-summary__wide">対象 {entity || '指定なし'}</span>
      </>}
      {!compact && <span className="timeline-condition-summary__sources">種別 {sourceLabel}</span>}
    </div>
  )
}

/** 対象の候補を並べる上限。超えた分は件数だけ出し、名前を詳しく入れてもらう。 */
export const ENTITY_CANDIDATE_LIMIT = 8

/** 対象が未確定のときの候補（4.4）。 */
export type EntityChoice = {
  /** 部分一致で絞っている対象名。 */
  readonly entity: string
  readonly candidates: readonly EntityCandidate[]
}

function EntityCandidates({ choice, vcenterName, onPick }: {
  choice: EntityChoice
  vcenterName: (id: string) => string
  onPick: (candidate: EntityCandidate) => void
}) {
  const { entity, candidates } = choice
  const shown = candidates.slice(0, ENTITY_CANDIDATE_LIMIT)
  const rest = candidates.length - shown.length
  return (
    <div className="timeline-bar__candidates" role="group" aria-label="対象の候補">
      {shown.length > 0 ? (
        <>
          <p className="hint">対象「{entity}」は名前の部分一致で、1 つに決まっていません。候補から決めると、影響範囲と変更を確かめられます。</p>
          <ul className="timeline-bar__candidate-list">
            {shown.map((candidate) => {
              const type = candidate.entityType && (ENTITY_TYPE_LABELS[candidate.entityType] ?? candidate.entityType)
              const where = `${type ? `${type}・` : ''}${candidate.entityMoid} / ${candidate.vcenterName ?? vcenterName(candidate.vcenterId)}`
              return (
                <li key={JSON.stringify([candidate.vcenterId, candidate.entityMoid])}>
                  <button type="button" className="btn btn--gray" onClick={() => onPick(candidate)}>
                    {candidate.entityName}（{where}）に決める
                  </button>
                </li>
              )
            })}
          </ul>
          {rest > 0 && <p className="hint">ほかに {rest} 件の候補があります。名前を詳しく入力すると絞れます。</p>}
        </>
      ) : (
        <p className="hint">この期間の出来事に一致する対象がありません。名前を見直すか、期間を広げてください。</p>
      )}
    </div>
  )
}

const ANCHOR_WINDOWS = [
  { label: '起点の前後 15 分', halfWidthMs: 15 * 60_000 },
  { label: '起点の前後 1 時間', halfWidthMs: 3_600_000 },
  { label: '起点の前後 6 時間', halfWidthMs: 6 * 3_600_000 },
] as const

/**
 * しきい値（%）の入力欄。入力中は文字列のまま持ち、Enter・フォーカスを外したときに確定する
 * （途中の値で API を呼ばないため）。0〜100 の数値でなければ確定せず、理由を示す。
 */
function ThresholdField({
  id,
  label,
  value,
  onCommit,
}: {
  id: string
  label: string
  value: number
  onCommit: (n: number) => void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const commit = () => {
    if (draft === null) return
    const n = draft.trim() === '' ? NaN : Number(draft)
    if (!isValidMetricThresholdPercent(n)) {
      setError(`${label.replace('（%）', '')}は 0〜100 の数値で入力してください。`)
      return
    }
    setError(null)
    setDraft(null)
    if (n !== value) onCommit(n)
  }

  return (
    <div className="timeline-bar__threshold">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        type="number"
        inputMode="decimal"
        min={0}
        max={100}
        step="any"
        className="toolbar__input--short"
        value={draft ?? String(value)}
        aria-invalid={error ? 'true' : undefined}
        aria-describedby={error ? `${id}-error` : undefined}
        onChange={(e) => {
          setDraft(e.target.value)
          setError(null)
        }}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit()
        }}
      />
      {error ? (
        <p id={`${id}-error`} className="timeline-bar__field-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/**
 * 条件の下書きの知らせ（6.2）。変わる内容と、「この条件で読み込む」「変更を取り消す」を出す。
 * 確かめるダイアログにはしない（条件を少しずつ変えるたびに止まるため）。
 */
function DraftNotice({ c, traceNotice, onCommit }: { c: Controller; traceNotice: string | null; onCommit: () => void }) {
  const [nowMs] = useState(() => Date.now())
  const changes = describeConditionChanges(c.conditions, c.draft, {
    timeZone: c.timeZone,
    nowMs: c.draftPeriod.resolvedAtMs || nowMs,
    vcenterName: (id) => c.vcenters.find((v) => v.id === id)?.name ?? `${id.slice(0, 8)}…`,
    pendingRange: c.pendingRangeParts,
  })
  return (
    <div className="timeline-bar__draft" role="group" aria-label="読み込んでいない条件の変更">
      <p className="timeline-bar__draft-title"><strong>条件を変えています。まだ読み込んでいません。</strong></p>
      {changes.length > 0 && (
        <ul className="timeline-bar__draft-changes">
          {changes.map((line) => <li key={line}>{line}</li>)}
        </ul>
      )}
      {traceNotice && <p className="hint">{traceNotice}</p>}
      {/* 下書きの期間（入力中の期間を含む）で読み込むと、拡大の履歴は消える（6.4）。 */}
      {(c.draft.range || c.pendingRangeParts) && c.canUndoZoom && <p className="hint">下書きの期間で読み込むと、拡大は外れます。</p>}
      <p className="timeline-bar__draft-actions">
        <button type="button" className="btn btn--filled" data-draft-commit onClick={onCommit}>この条件で読み込む</button>
        <button type="button" className="btn btn--gray" onClick={c.discardDraft}>変更を取り消す</button>
      </p>
    </div>
  )
}

/** 期間・vCenter・対象・種別などの変更は下書きに書き、「この条件で読み込む」で読み込む（6.1）。 */
export function TimelineConditionBar({
  c, compactOpen, onCompactOpenChange, onEditingChange, headingRef, entityChoice = null, onPickEntity, onCommitDraft, draftTraceNotice = null, ref,
}: {
  c: Controller
  /** 欄を開いているか。畳んだ欄は、見出しの条件の要約と「調査条件を変える」・「条件を表示」から開く（Issue #544）。 */
  compactOpen: boolean
  onCompactOpenChange: (open: boolean) => void
  /** 欄の中の入力に焦点が入った・出たとき。入力の途中は、読み込みが済んでも畳まない。 */
  onEditingChange?: (editing: boolean) => void
  headingRef: Ref<HTMLHeadingElement>
  /** 対象が未確定のときの候補。表示中の結果が今の条件のものでないときは null。 */
  entityChoice?: EntityChoice | null
  onPickEntity?: (candidate: EntityCandidate) => void
  /** 「この条件で読み込む」。要確認を付けるかを決めるため、パネルが包んで渡す。 */
  onCommitDraft: () => void
  /** 調査の跡があるときに下書きの知らせへ添える文（6.2）。 */
  draftTraceNotice?: string | null
  ref?: Ref<HTMLElement>
}) {
  // 欄には、確定した条件に下書きを重ねた値を出す（6.1）。起点は下書きを通さないので確定した値。
  const { draftConditions: conditions, timeZone } = c
  const { range, anchor, entityMoid } = conditions
  const visibleEntityMoid = c.entityInputEdited ? null : entityMoid
  const entityInputId = useId()
  const entityMoidId = `${entityInputId}-moid`
  const controlsId = useId()
  // 入力中の文字列。Enter・フォーカスを外したときに確定する（途中の値で API を呼ばないため）
  const [minScoreDraft, setMinScoreDraft] = useState<string | null>(null)
  const minScoreInput = minScoreDraft ?? String(conditions.minScore)

  const commitMinScore = () => {
    if (minScoreDraft === null) return
    const n = Number(minScoreDraft)
    if (minScoreDraft.trim() !== '' && Number.isInteger(n) && n >= 0 && n <= 100 && n !== conditions.minScore) {
      c.setMinScore(n)
    }
    setMinScoreDraft(null)
  }

  const { selection, endpoints, resolvedAtMs } = c.draftPeriod
  const rangeLabel = formatTimelineRangeLabel(selection, endpoints, timeZone, resolvedAtMs)
  const rollingDuration = range.mode === 'rolling' ? range.durationMs : null
  const anchorLabel = anchor ? formatIsoInTimeZone(anchor, timeZone) : null
  const draftAnchorWindow = c.draft.range?.kind === 'anchorWindow' ? c.draft.range.halfWidthMs : null

  const controls = (
    <>
      <div className="timeline-bar__period">
        <div className="timeline-bar__presets" role="group" aria-label="期間のプリセット">
          {TIMELINE_ROLLING_PRESETS.map((p) => (
            <button
              key={p.key}
              type="button"
              className={`btn ${rollingDuration === p.durationMs ? 'btn--filled' : 'btn--gray'}`}
              aria-pressed={rollingDuration === p.durationMs}
              onClick={() => c.selectRollingPreset(p.durationMs)}
            >
              {p.label}
            </button>
          ))}
          {anchor ? (
            <>
              <span className="timeline-bar__sep" aria-hidden="true" />
              {ANCHOR_WINDOWS.map((w) => (
                <button
                  key={w.label}
                  type="button"
                  className={`btn ${draftAnchorWindow === w.halfWidthMs ? 'btn--filled' : 'btn--gray'}`}
                  aria-pressed={draftAnchorWindow === w.halfWidthMs}
                  onClick={() => c.selectAnchorWindow(w.halfWidthMs)}
                >
                  {w.label}
                </button>
              ))}
            </>
          ) : null}
        </div>

        {anchorLabel ? (
          <p className="timeline-bar__anchor">
            起点: <strong>{anchorLabel}</strong>{' '}
            <button type="button" className="btn btn--gray" onClick={() => c.setAnchor(null)}>
              起点を解除
            </button>
          </p>
        ) : null}

        <p className="timeline-bar__range-label">{rangeLabel}</p>
        <form
          className="timeline-bar__range-form"
          onSubmit={(e) => {
            e.preventDefault()
            c.applyRangeParts()
          }}
        >
          <ZonedRangeDetails
            summaryLabel="期間を指定"
            hint="開始と終了を入力して「この期間にする」（または Enter）を押すと、その期間を固定して下書きに入れます。読み込むのは「この条件で読み込む」を押したときです。時刻は設定のタイムゾーンで入力します。"
            value={c.rangeParts}
            onChange={c.setRangeParts}
            footer={
              <p>
                <button type="submit" className="btn btn--gray">
                  この期間にする
                </button>
              </p>
            }
          />
          {c.rangeInputError ? (
            <p className="timeline-bar__field-error" role="alert">
              {c.rangeInputError}
            </p>
          ) : null}
          {/* 値を変えずに「この期間にする」を押したときは、黙っていないで一言出す。 */}
          <p className="timeline-bar__range-note hint" role="status">{c.rangeNote}</p>
        </form>
      </div>

      <div className="timeline-bar__filters">
        <label>
          vCenter
          <select value={conditions.vcenterId} onChange={(e) => c.setVcenterId(e.target.value)}>
            <option value="">すべて</option>
            {/* 一覧に無い vCenter（削除済み・URL の誤りなど）を「すべて」と見せない */}
            {c.vcentersLoaded && conditions.vcenterId && !c.vcenters.some((v) => v.id === conditions.vcenterId) ? (
              <option value={conditions.vcenterId}>不明な vCenter（{conditions.vcenterId.slice(0, 8)}…）</option>
            ) : null}
            {c.vcenters.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name}
              </option>
            ))}
          </select>
        </label>
        <label className="timeline-bar__entity" htmlFor={entityInputId}>
          対象（ホスト・VM 名）
          <input
            id={entityInputId}
            type="search"
            value={c.entityInput}
            onChange={(e) => c.setEntityInput(e.target.value)}
            placeholder={visibleEntityMoid ? undefined : '部分一致'}
            autoComplete="off"
            aria-describedby={visibleEntityMoid ? entityMoidId : undefined}
          />
        </label>
        <fieldset className="timeline-bar__sources">
          <legend>種別</legend>
          {TIMELINE_SOURCE_KINDS.map((kind) => (
            <label key={kind} className="timeline-bar__check">
              <input
                type="checkbox"
                checked={conditions.sources.includes(kind)}
                disabled={conditions.sources.length === 1 && conditions.sources.includes(kind)}
                onChange={() => c.toggleSource(kind)}
              />
              {KIND_LABELS[kind]}
            </label>
          ))}
        </fieldset>
        <details className="toolbar__filters-details timeline-bar__advanced">
          <summary className="toolbar__filters-summary">
            <span className="toolbar__filters-summary__title">詳細設定</span>
            <span className="toolbar__filters-summary__preview">
              最小スコア {conditions.minScore}・CPU {formatPct(conditions.cpuThresholdPct)}・メモリ {formatPct(conditions.memoryThresholdPct)}
            </span>
          </summary>
          <p className="hint toolbar__filters-hint">
            イベントはスコアがこの値以上のものを一覧に出します。構成変更は最小スコアに関係なく表示します。件数の推移グラフの「その他のイベント」には、この値に満たないイベントも含まれます。
          </p>
          <label className="timeline-bar__min-score">
            最小スコア
            <input
              type="number"
              inputMode="numeric"
              min={0}
              max={100}
              step={1}
              className="toolbar__input--short"
              value={minScoreInput}
              onChange={(e) => setMinScoreDraft(e.target.value)}
              onBlur={commitMinScore}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitMinScore()
              }}
            />
          </label>
          <p className="hint toolbar__filters-hint">
            メトリクスは、CPU 使用率とメモリ使用率がこの値を超えた区間を出します。ディスクとネットワークは対象外です（値が KB/s で、％のしきい値を当てられないため）。
          </p>
          <div className="timeline-bar__thresholds">
            <ThresholdField
              id="timeline-threshold-cpu"
              label="CPU 使用率のしきい値（%）"
              value={conditions.cpuThresholdPct}
              onCommit={c.setCpuThreshold}
            />
            <ThresholdField
              id="timeline-threshold-memory"
              label="メモリ使用率のしきい値（%）"
              value={conditions.memoryThresholdPct}
              onCommit={c.setMemoryThreshold}
            />
          </div>
        </details>
        {visibleEntityMoid ? (
          <div className="timeline-bar__entity-match">
            <small id={entityMoidId} className="timeline-bar__entity-moid">
              moid で一致（{visibleEntityMoid}）
            </small>
            <button type="button" className="btn btn--gray" aria-label="moid の指定を外す" onClick={c.clearEntity}>
              指定を外す
            </button>
          </div>
        ) : null}
      </div>
      {c.hasDraft && <DraftNotice c={c} traceNotice={draftTraceNotice} onCommit={onCommitDraft} />}
      {entityChoice && onPickEntity ? (
        <EntityCandidates
          choice={entityChoice}
          vcenterName={(id) => c.vcenters.find((v) => v.id === id)?.name ?? `${id.slice(0, 8)}…`}
          onPick={onPickEntity}
        />
      ) : null}
    </>
  )

  return (
    <section ref={ref} className="timeline-bar" aria-label="タイムラインの条件" data-collapsed={!compactOpen || undefined}>
      <h2 ref={headingRef} tabIndex={-1} className="timeline-group-title">調査条件</h2>
      {/* 次の読み込みが終わると消える。待たずに閉じることもできる。 */}
      {c.draftDiscardedNotice && (
        <div className="timeline-bar__discarded">
          <p role="status">{c.draftDiscardedNotice}</p>
          <button type="button" className="btn btn--gray" onClick={c.dismissDraftDiscarded}>閉じる</button>
        </div>
      )}
      <div className="timeline-bar__compact">
        <button type="button" className="btn btn--gray" aria-expanded={compactOpen} aria-controls={controlsId}
          onClick={() => onCompactOpenChange(!compactOpen)}>
          {compactOpen ? '条件を閉じる' : '条件を表示'}
        </button>
        {!compactOpen && <TimelineConditionSummary c={c} compact />}
        {!compactOpen && c.hasDraft && <span className="timeline-bar__draft-pending">読み込んでいない変更があります</span>}
      </div>
      <div id={controlsId} className="timeline-bar__controls" data-expanded={compactOpen}
        onFocus={() => onEditingChange?.(true)}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) onEditingChange?.(false)
        }}
      >
        {controls}
      </div>
    </section>
  )
}
