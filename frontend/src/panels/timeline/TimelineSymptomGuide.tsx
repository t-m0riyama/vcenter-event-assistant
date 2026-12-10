import type { RefObject } from 'react'

import { SymptomStartButton } from '../../components/SymptomStart'
import type { TimelineSymptomId } from '../../routing/timelineHash'
import { findSymptom, symptomView, type SymptomTargetKind } from './symptoms'
import { ENTITY_TYPE_LABELS } from './timelineLabels'

/** 案内が使う、調査条件の対象。`detailHref` は vCenter と moid が分かるときだけ。 */
export type SymptomGuideTarget = { readonly kind: SymptomTargetKind; readonly detailHref: string | null }

const typeLabel = (type: string) => ENTITY_TYPE_LABELS[type] ?? type

/**
 * タイムラインの症状の案内（Issue #554）。症状から開いたときだけ、調査条件の上に出す。
 * 症状の名前と見るところを出し、原因は判定しない。条件を変えても残し、「案内を閉じる」で外す。
 * 見るところは、調査条件の対象の種類（moid の形）で出し分ける。
 * 症状から開いていないときの入口は、手掛かりの要約の行に並べる（行を増やさない）。
 */
export function TimelineSymptomGuide({ symptom, target, onClose, onNavigate, startButtonRef }: {
  symptom: TimelineSymptomId | null
  target: SymptomGuideTarget
  onClose: () => void
  onNavigate?: (hash: string) => void
  /** 案内の中の「症状から調査を始める」（ダイアログを閉じたら戻す先）。 */
  startButtonRef?: RefObject<HTMLButtonElement | null>
}) {
  const current = findSymptom(symptom)
  if (!current) return null
  const view = symptomView(current, target.kind)
  return (
    <section className="timeline-symptom-guide" aria-label="症状の案内">
      <p className="timeline-symptom-guide__title">
        症状「<strong>{current.label}</strong>」から調査しています
      </p>
      <p className="hint">症状で確かめることが多い条件で開いています。原因は判定していません。条件は調査条件で変えられます。</p>
      {view.mismatch && target.kind && (
        <p className="hint">
          絞った対象（{typeLabel(target.kind)}）は、この症状で選べる対象（{current.targetTypes.map(typeLabel).join('・') || 'なし'}）ではありません。見るところは、対象を選ばないときのものです。
        </p>
      )}
      <div className="timeline-symptom-guide__checks">
        <p>見るところ</p>
        <ul aria-label="見るところ">
          {view.checks.map((check) => <li key={check.label}>{check.label}</li>)}
        </ul>
        {target.detailHref && (
          <p className="hint"><a href={target.detailHref}>対象の詳細を開く（状態の変化）</a></p>
        )}
      </div>
      <div className="timeline-symptom-guide__actions">
        <SymptomStartButton onNavigate={onNavigate} buttonRef={startButtonRef} />
        <button type="button" className="btn btn--gray" onClick={onClose}>案内を閉じる</button>
      </div>
    </section>
  )
}
