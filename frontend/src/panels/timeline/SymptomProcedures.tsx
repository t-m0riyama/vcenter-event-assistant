import { useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../../api'
import { fetchDiagnosticProcedures } from '../../api/diagnostics'
import type { DiagnosticProcedure } from '../../api/schemas/diagnostics'
import { toErrorMessage } from '../../utils/errors'

type Load =
  | { status: 'idle' | 'loading' | 'forbidden' }
  | { status: 'failed'; message: string }
  | { status: 'ready'; procedures: DiagnosticProcedure[] }

/**
 * 症状の案内の対応手順（Issue #554 の PR2）。組み込みの障害パターンに同梱した手順を、開いたときに 1 回だけ取得し、
 * 症状の表の順に出す。手順の画面は無いので、画面の中に開閉で出す。診断コマンドは名前だけを出し、実行はインシデントから。
 */
export function SymptomProcedures({ patternIds }: { patternIds: readonly string[] }) {
  const [open, setOpen] = useState(false)
  const [load, setLoad] = useState<Load>({ status: 'idle' })
  const controller = useRef<AbortController | null>(null)
  const panelId = useId()
  useEffect(() => () => controller.current?.abort(), [])

  const fetchProcedures = () => {
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    setLoad({ status: 'loading' })
    fetchDiagnosticProcedures(current.signal).then(
      (all) => {
        if (current.signal.aborted) return
        const byId = new Map(all.map((procedure) => [procedure.pattern_id, procedure]))
        setLoad({ status: 'ready', procedures: patternIds.flatMap((id) => byId.get(id) ?? []) })
      },
      (error: unknown) => {
        if (current.signal.aborted) return
        setLoad(error instanceof ApiError && error.status === 403
          ? { status: 'forbidden' }
          : { status: 'failed', message: toErrorMessage(error) })
      },
    )
  }
  const toggle = () => {
    if (!open && load.status === 'idle') fetchProcedures()
    setOpen(!open)
  }

  return (
    <div className="timeline-symptom-guide__procedures">
      <button type="button" className="btn btn--gray" aria-expanded={open} aria-controls={panelId} onClick={toggle}>
        対応手順（{patternIds.length} 件）
      </button>
      {open && (
        // 高さを決めて中でスクロールするので、キーボードでも動かせるようにする（CSS の注記を参照）
        <div id={panelId} className="timeline-symptom-guide__procedure-panel" role="region" aria-label="対応手順の内容" tabIndex={0}>
          {load.status === 'loading' && <p className="hint" role="status">対応手順を読み込み中…</p>}
          {load.status === 'forbidden' && <p className="hint">対応手順を見る権限がありません。</p>}
          {load.status === 'failed' && (
            <>
              <p role="alert">対応手順を取得できませんでした。{load.message}</p>
              <button type="button" className="btn btn--gray" onClick={fetchProcedures}>対応手順を再試行</button>
            </>
          )}
          {load.status === 'ready' && (load.procedures.length === 0
            ? <p className="hint">この症状の対応手順は見つかりませんでした。</p>
            : (
              <ul aria-label="対応手順">
                {load.procedures.map((procedure) => (
                  <li key={procedure.pattern_id}>
                    <h4>{procedure.title}</h4>
                    <ol>
                      {procedure.steps.map((step, index) => (
                        <li key={index}>
                          {step.text}
                          {step.commands.length > 0 && (
                            <span className="hint"> 診断コマンド: {step.commands.map(({ title }) => title).join('、')}</span>
                          )}
                        </li>
                      ))}
                    </ol>
                  </li>
                ))}
              </ul>
            ))}
          <p className="hint">診断コマンドの実行は、インシデントの詳細から行います（admin が、サーバーで診断を有効にしているときだけ）。</p>
        </div>
      )}
    </div>
  )
}
