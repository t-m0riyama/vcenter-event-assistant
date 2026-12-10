import { SymptomStartButton } from '../../components/SymptomStart'
import type { TimelineSymptomId } from '../../routing/timelineHash'
import { findSymptom } from './symptoms'

/**
 * タイムラインの症状の案内（Issue #554）。症状から開いたときだけ、調査条件の上に出す。
 * 症状の名前と見るところを出し、原因は判定しない。条件を変えても残し、「案内を閉じる」で外す。
 * 症状から開いていないときの入口は、手掛かりの要約の行に並べる（行を増やさない）。
 */
export function TimelineSymptomGuide({ symptom, onClose, onNavigate }: {
  symptom: TimelineSymptomId | null
  onClose: () => void
  onNavigate?: (hash: string) => void
}) {
  const current = findSymptom(symptom)
  if (!current) return null
  return (
    <section className="timeline-symptom-guide" aria-label="症状の案内">
      <p className="timeline-symptom-guide__title">
        症状「<strong>{current.label}</strong>」から調査しています
      </p>
      <p className="hint">症状で確かめることが多い条件で開いています。原因は判定していません。条件は調査条件で変えられます。</p>
      <div className="timeline-symptom-guide__checks">
        <p>見るところ</p>
        <ul>
          {current.checks.map((check) => <li key={check}>{check}</li>)}
        </ul>
      </div>
      <div className="timeline-symptom-guide__actions">
        <SymptomStartButton onNavigate={onNavigate} />
        <button type="button" className="btn btn--gray" onClick={onClose}>案内を閉じる</button>
      </div>
    </section>
  )
}
