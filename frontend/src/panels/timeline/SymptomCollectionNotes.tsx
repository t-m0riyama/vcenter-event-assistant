import { useEffect, useState } from 'react'

import { ApiError } from '../../api'
import { toErrorMessage } from '../../utils/errors'
import { collectionNotes, fetchCollectionFacts, type CollectionFacts, type CollectionScope } from './symptomCollection'

type Load =
  | { status: 'loading' | 'forbidden' }
  | { status: 'failed'; message: string }
  | { status: 'ready'; facts: CollectionFacts }

/**
 * 手掛かりが 0 件のときの、収集していないデータの注記（Issue #554）。出したときに 1 回だけ収集の状態を取得する。
 * 親は期間・vCenter が変わったら `key` で作り直す。権限が無いときは注記を出さず、確かめられないことだけを出す。
 */
export function SymptomCollectionNotes({ request }: {
  request: CollectionScope & { readonly from: string; readonly to: string }
}) {
  const [load, setLoad] = useState<Load>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const noVcenter = request.vcenterCount === 0
  const { from, to, vcenterId } = request
  useEffect(() => {
    if (noVcenter) return
    const controller = new AbortController()
    fetchCollectionFacts({ from, to, vcenterId }, controller.signal).then(
      (facts) => {
        if (!controller.signal.aborted) setLoad({ status: 'ready', facts })
      },
      (error: unknown) => {
        if (controller.signal.aborted) return
        setLoad(error instanceof ApiError && (error.status === 401 || error.status === 403)
          ? { status: 'forbidden' }
          : { status: 'failed', message: toErrorMessage(error) })
      },
    )
    return () => controller.abort()
  }, [noVcenter, from, to, vcenterId, attempt])

  const notes = noVcenter ? ['vCenter が登録されていません。']
    : load.status === 'ready' ? collectionNotes(load.facts, request) : []
  return (
    <div className="timeline-symptom-guide__collection">
      {!noVcenter && load.status === 'loading' && <p className="hint" role="status">収集の状態を確かめています…</p>}
      {!noVcenter && load.status === 'forbidden' && <p className="hint">収集の状態は確かめられません。</p>}
      {!noVcenter && load.status === 'failed' && (
        <p className="hint">
          収集の状態を取得できませんでした。{load.message}{' '}
          <button type="button" className="btn btn--gray" onClick={() => {
            setLoad({ status: 'loading' })
            setAttempt((n) => n + 1)
          }}>収集の状態を再試行</button>
        </p>
      )}
      {notes.length > 0 && (
        <>
          <p>収集の状態から分かること</p>
          <ul aria-label="収集の状態">{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </>
      )}
    </div>
  )
}
