import { useId, useState, type RefObject } from 'react'

import { SymptomStartButton } from '../../components/SymptomStart'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import type { TimelineSourceKind, TimelineSymptomId } from '../../routing/timelineHash'
import { SymptomCollectionNotes } from './SymptomCollectionNotes'
import { SymptomProcedures } from './SymptomProcedures'
import {
  findSymptom, symptomMetricLinks, symptomView, type SymptomCheckPlace, type SymptomMetricScope, type SymptomTargetKind,
} from './symptoms'
import { ENTITY_TYPE_LABELS } from './timelineLabels'

const NO_RESULT: SymptomMetricScope = { from: '', to: '', vcenterId: null, entityMoid: null, entityName: null }

/** 案内が使う、調査条件の対象。`detailHref` は vCenter と moid が分かるときだけ。 */
export type SymptomGuideTarget = { readonly kind: SymptomTargetKind; readonly detailHref: string | null }

/**
 * 0 件の案内の期間を広げる操作。
 * - `backward`: 終わりを保ち、始まりを前へ広げる（`widenRangeBackward`）。
 * - `list`: 一覧も空で、一覧に「期間を広げる」がある。案内にはボタンを重ねず、一覧の操作を指す。
 * - `limit`: 期間が上限（90 日）で、これ以上広げられない。
 */
export type SymptomWiden = { readonly kind: 'backward'; readonly onWiden: () => void } | { readonly kind: 'list' } | { readonly kind: 'limit' }

/** 手掛かりが 0 件のときの案内に渡すもの（`emptyClueNotes` の注記と、広げ方・収集の状態を引く条件）。 */
export type SymptomEmptyClues = {
  readonly notes: readonly string[]
  readonly widen: SymptomWiden
  /** 読み込んだ結果の期間・vCenter・種別と、登録されている vCenter の数（分からなければ null）。 */
  readonly collection: {
    readonly from: string
    readonly to: string
    readonly vcenterId: string | null
    readonly vcenterCount: number | null
    readonly sources: readonly TimelineSourceKind[]
  }
}

const typeLabel = (type: string) => ENTITY_TYPE_LABELS[type] ?? type

/**
 * タイムラインの症状の案内（Issue #554）。症状から開いたときだけ、調査条件の上に出す。原因は判定しない。
 *
 * 一覧を押し下げないよう、ふだんは操作の行（症状の名前・確かめるメトリクス・「見るところ」と「対応手順」の開閉・入口・
 * 「案内を閉じる」。幅が足りなければ折り返す）と 1 行の注意書きだけにする。
 * 症状・対象・期間を替えたとき、前の症状・条件で控えた中身は出さない（手順と見るところの開閉は症状ごと、収集の状態は期間・vCenter ごと）。見るところと対応手順は開閉の中に出し、
 * 対応手順は高さを決めて中でスクロールする。手掛かりが 0 件のときの案内は、出すときは開いたまま出す。
 * 見るところとメトリクスは、調査条件の対象の種類（moid の形）で出し分ける。条件を変えても残し、「案内を閉じる」で外す。
 */
export function TimelineSymptomGuide({
  symptom, target, onClose, onNavigate, startButtonRef, metrics, onOpenInMetrics, emptyClues, onOpenCheck,
}: {
  symptom: TimelineSymptomId | null
  target: SymptomGuideTarget
  onClose: () => void
  onNavigate?: (hash: string) => void
  /** 案内の中の「症状から調査を始める」（ダイアログを閉じたら戻す先）。 */
  startButtonRef?: RefObject<HTMLButtonElement | null>
  /** 読み込んだ結果の期間・vCenter・対象。結果が無いあいだは null（メトリクスを押せない）。 */
  metrics: SymptomMetricScope | null
  onOpenInMetrics?: (focus: MetricsFocus) => void
  /** 手掛かりが 0 件のときの案内。0 件でなければ null。 */
  emptyClues: SymptomEmptyClues | null
  /** 見るところの項目の行き先（手掛かりのタブ・区画）へ移る。 */
  onOpenCheck?: (place: Exclude<SymptomCheckPlace, null>) => void
}) {
  // 見るところを開いた症状。別の症状に替えたら閉じる（対象だけを替えたときは開いたまま、項目を新しい対象の種類にする）
  const [checksOpenFor, setChecksOpenFor] = useState<TimelineSymptomId | null>(null)
  const checksId = useId()
  const current = findSymptom(symptom)
  if (!current) return null
  const checksOpen = checksOpenFor === current.id
  const setChecksOpen = (open: boolean) => setChecksOpenFor(open ? current.id : null)
  const view = symptomView(current, target.kind)
  // 結果が無いあいだも名前は出し、押せなくする
  const links = symptomMetricLinks(view.metricKeys, metrics ?? NO_RESULT)
  return (
    <section className="timeline-symptom-guide" aria-label="症状の案内">
      <div className="timeline-symptom-guide__bar">
        <p className="timeline-symptom-guide__title">
          症状「<strong>{current.label}</strong>」から調査しています
        </p>
        {links.length > 0 && (
          <ul className="timeline-symptom-guide__metrics" aria-label="確かめるメトリクス">
            {links.map((link) => {
              const scope = link.narrowed ? `（${link.focus.entityName}）`
                : !metrics?.entityMoid ? ''
                  : link.key.startsWith('datastore.') ? '（すべてのデータストア）' : '（対象で絞らない）'
              return (
                <li key={link.key}>
                  <button type="button" className="btn btn--gray" disabled={!metrics || !onOpenInMetrics}
                    aria-label={`${link.name}をグラフで開く${scope}`} onClick={() => onOpenInMetrics?.(link.focus)}>
                    {link.name}{scope && <small>{scope}</small>}
                  </button>
                </li>
              )
            })}
          </ul>
        )}
        <button type="button" className="btn btn--gray" aria-expanded={checksOpen} aria-controls={checksId}
          onClick={() => setChecksOpen(!checksOpen)}>
          見るところ（{view.checks.length} 件）
        </button>
        {checksOpen && (
          <div id={checksId} className="timeline-symptom-guide__panel timeline-symptom-guide__checks">
            {view.mismatch && target.kind && (
              <p className="hint">
                絞った対象（{typeLabel(target.kind)}）は、この症状で選べる対象（{current.targetTypes.map(typeLabel).join('・') || 'なし'}）ではありません。見るところは、対象を選ばないときのものです。
              </p>
            )}
            <ul aria-label="見るところ">
              {view.checks.map(({ label, place }) => (
                <li key={label}>
                  {place && onOpenCheck
                    ? <button type="button" className="timeline-link" onClick={() => onOpenCheck(place)}>{label}</button>
                    : label}
                </li>
              ))}
            </ul>
            {target.detailHref && (
              <p className="hint"><a href={target.detailHref}>対象の詳細を開く（状態の変化）</a></p>
            )}
          </div>
        )}
        {/*
          手順は症状ごとに絞って控えるので、症状を替えたら作り直す（開閉・取得した手順を捨てる）。
          作り直すと前の要求は中止され、取得中に替えても前の症状の応答は入らない。
        */}
        {current.procedurePatternIds.length > 0 && <SymptomProcedures key={current.id} patternIds={current.procedurePatternIds} />}
        <SymptomStartButton onNavigate={onNavigate} buttonRef={startButtonRef} />
        <button type="button" className="btn btn--gray" onClick={onClose}>案内を閉じる</button>
      </div>
      <p className="hint timeline-symptom-guide__note">
        症状で確かめることが多い条件で開いています。原因は判定していません。条件は調査条件で変えられます。
        {!metrics && links.length > 0 && 'メトリクスは、読み込むと同じ期間でグラフを開けます。'}
      </p>
      {emptyClues && <EmptyClues emptyClues={emptyClues} symptomId={current.id} metricKeys={view.metricKeys} />}
    </section>
  )
}

function EmptyClues({ emptyClues, symptomId, metricKeys }: {
  emptyClues: SymptomEmptyClues
  symptomId: TimelineSymptomId
  metricKeys: readonly string[]
}) {
  const { notes, widen, collection } = emptyClues
  return (
    <section className="timeline-symptom-guide__empty" aria-label="手掛かりが見つからないとき">
      <p role="status">この条件では、障害パターン・構成変更・初出・平常比較で自動で見つけた手掛かりは 0 件でした。</p>
      <p className="hint">
        最初の兆候と影響の大きい対象は数えていません。0 件でも、障害が起きていないとは限りません。期間の外の出来事は手掛かりに入りません。
      </p>
      {notes.length > 0 && (
        <>
          <p>手掛かりに入っていないもの</p>
          <ul aria-label="手掛かりに入っていないもの">{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </>
      )}
      <SymptomCollectionNotes
        key={JSON.stringify([collection.from, collection.to, collection.vcenterId, collection.vcenterCount])}
        request={{ ...collection, metricKeys, symptomId }}
      />
      {widen.kind === 'backward' && (
        <p className="timeline-symptom-guide__widen">
          <button type="button" className="btn btn--gray" onClick={widen.onWiden}>期間を前へ広げる</button>
          <span className="hint">終わりはそのままで、始まりを前へ広げます。</span>
        </p>
      )}
      {widen.kind === 'list' && <p className="hint">出来事の一覧の「期間を広げる」で、期間を広げられます。</p>}
      {widen.kind === 'limit' && <p className="hint">これ以上広げられません（期間の上限は 90 日です）。</p>}
    </section>
  )
}
