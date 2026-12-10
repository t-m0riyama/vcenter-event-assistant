import { SymptomStartButton } from '../../components/SymptomStart'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import type { TimelineSymptomId } from '../../routing/timelineHash'
import { SymptomProcedures } from './SymptomProcedures'
import { findSymptom, symptomMetricLinks, type SymptomMetricScope } from './symptoms'

const NO_RESULT: SymptomMetricScope = { from: '', to: '', vcenterId: null, entityMoid: null, entityName: null }

/**
 * タイムラインの症状の案内（Issue #554）。症状から開いたときだけ、調査条件の上に出す。
 * 症状の名前・見るところ・確かめるメトリクス・対応手順と、手掛かりが 0 件のときの案内を出し、原因は判定しない。
 * 条件を変えても残し、「案内を閉じる」で外す。
 * 症状から開いていないときの入口は、手掛かりの要約の行に並べる（行を増やさない）。
 */
export function TimelineSymptomGuide({ symptom, onClose, onNavigate, metrics, onOpenInMetrics, emptyClues, onWiden }: {
  symptom: TimelineSymptomId | null
  onClose: () => void
  onNavigate?: (hash: string) => void
  /** 読み込んだ結果の期間・vCenter・対象。結果が無いあいだは null（メトリクスを押せない）。 */
  metrics: SymptomMetricScope | null
  onOpenInMetrics?: (focus: MetricsFocus) => void
  /** 手掛かりが 0 件のときの注記（`emptyClueNotes`）。0 件でなければ null。 */
  emptyClues: { notes: readonly string[] } | null
  onWiden: () => void
}) {
  const current = findSymptom(symptom)
  if (!current) return null
  // 結果が無いあいだも名前は出し、押せなくする
  const links = symptomMetricLinks(current, metrics ?? NO_RESULT)
  return (
    // 1024px 以上では 2 列に並べ、一覧を押し下げる量を抑える（0 件の案内は右の列）
    <section className={`timeline-symptom-guide${emptyClues ? ' timeline-symptom-guide--empty' : ''}`} aria-label="症状の案内">
      <div className="timeline-symptom-guide__head">
        <p className="timeline-symptom-guide__title">
          症状「<strong>{current.label}</strong>」から調査しています
        </p>
        <p className="hint">症状で確かめることが多い条件で開いています。原因は判定していません。条件は調査条件で変えられます。</p>
      </div>
      <div className="timeline-symptom-guide__checks">
        <p>見るところ</p>
        <ul aria-label="見るところ">
          {current.checks.map((check) => <li key={check}>{check}</li>)}
        </ul>
      </div>
      {emptyClues && (
        <section className="timeline-symptom-guide__empty" aria-label="手掛かりが見つからないとき">
          <p>この条件では、自動で見つけた手掛かりは 0 件でした。0 件でも、障害が起きていないとは限りません。期間の外の出来事は手掛かりに入りません。</p>
          {emptyClues.notes.length > 0 && (
            <>
              <p>手掛かりに入っていないもの</p>
              <ul>{emptyClues.notes.map((note) => <li key={note}>{note}</li>)}</ul>
            </>
          )}
          <button type="button" className="btn btn--gray" onClick={onWiden}>期間を広げる</button>
        </section>
      )}
      {links.length > 0 && (
        <div className="timeline-symptom-guide__metrics">
          <p>確かめるメトリクス{!metrics && <span className="hint">（読み込むと、同じ期間でグラフを開けます。）</span>}</p>
          <ul aria-label="確かめるメトリクス">
            {links.map((link) => {
              const scope = link.narrowed ? `（${link.focus.entityName}）` : metrics?.entityMoid ? '（対象で絞らない）' : ''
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
        </div>
      )}
      <div className="timeline-symptom-guide__actions">
        <SymptomStartButton onNavigate={onNavigate} />
        <button type="button" className="btn btn--gray" onClick={onClose}>案内を閉じる</button>
        {/* 開閉のボタンは操作の行に並べ、開いた手順は行の下に全幅で出す */}
        {current.procedurePatternIds.length > 0 && <SymptomProcedures patternIds={current.procedurePatternIds} />}
      </div>
    </section>
  )
}
